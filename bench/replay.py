"""Zero-cost replay ceiling of tool-output compression (P2-6).

Replays recorded sessions (no model call, no network) and asks: if the
clean-room compressor had rewritten every Bash result the host lets a
PostToolUse hook rewrite, what share of the session's cost would it have
saved at most?

For each shell result it
  1. classifies the host event from the exit code and the P1-1 rules
     (tokenme.hostcaps, tokenme.cmdline): a non-zero exit (other than a
     benign exit 1 of grep/rg/diff/...) is the failure event and is never
     substituted; a masked exit (`pytest || true`, `... | tail`) arrives as a
     success and is compressed in failure mode (exit code unknown);
  2. applies the host-cap counterfactual: a success above INLINE_CAP_CHARS is
     seen as a PREVIEW_CHARS preview, a failure as a FAILURE_EXCERPT_CHARS
     head+tail excerpt. A substitution only counts when the compressed text is
     inline (<= INLINE_CAP_CHARS) and smaller than what the host would show;
  3. runs the clean-room compressor (bench/_cleanroom/proto, through
     PrototypeAdapter until P3-2 lands) on reachable items only.

  item saving (USD) = saved tokens x price weight
  price weight      = (first-read price + (reads - 1) x cached-input price) / 1e6
  ceiling           = sum of item savings / sum of session costs   (per stratum)

`reads` is the number of later model requests that carry the result in
context (until a compaction). The first read writes the cache (Claude) or is
uncached input (Codex); every later read is a cache read. Session cost is the
P1-4 ledger priced with tokenme.pricing.

Codex: hostcaps.CODEX_SUBSTITUTION is False, so no Codex item is reachable;
its numbers are reported as an offline counterfactual only. Codex JSONL has
no per-request usage, so its `reads` is approximated by the number of later
model-produced items (labelled in the report).

Also reported, for the deferred dedup and nudge decisions: the exact-repeat
share (tokens of results identical to an earlier result in the same session,
over all tool-output tokens) and the share of sessions with an
identical-failure streak (two or more consecutive failing results with the
same command and output).

Usage:
  python bench/replay.py run PATH... [--host auto|claude-code|codex] [--json OUT]
                                     [--md bench/REPLAY_CEILING.md] [--model M]
  python bench/replay.py h2h [--live]     # the h2h corpus check (25.4% claim)

Dev tooling (Python 3.10+); nothing in the runtime package imports it.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_ROOT = os.path.dirname(HERE)
if CODE_ROOT not in sys.path:
    sys.path.insert(0, CODE_ROOT)

from tokenme import cmdline, hostcaps  # noqa: E402

PROTO = os.path.join(HERE, "_cleanroom", "proto", "tokenme_compress.py")
H2H = os.path.join(HERE, "_cleanroom", "h2h")
DECISION_CEILING = 0.02          # cc_compress is scheduled only at >= 2% ...
DECISION_MIN_TRANSCRIPTS = 50    # ... on at least 50 pilot or dev transcripts
REPEAT_THRESHOLD = 0.01          # dedup reconsidered at >= 1% of tool-output tokens
STREAK_THRESHOLD = 0.05          # nudge reconsidered at >= 5% of sessions
READ_PROGRAMS = frozenset({"cat", "bat", "batcat", "less", "more", "nl", "type",
                           "get-content", "gc"})
SHELL_TOOLS = frozenset({"Bash", "shell", "command_execution"})
FIRST_READ = {"claude-code": "cache_write_5m", "codex": "input"}
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


# --------------------------------------------------------------------------
# Token counting
# --------------------------------------------------------------------------

def count_tokens(text):
    """(tokens, method): o200k via tiktoken when its BPE is cached, else '~est'."""
    from tokenme import estimate
    estimate.quiet_notice()
    return estimate.count(text or "")


# --------------------------------------------------------------------------
# Classification (host event, reachability, host-cap counterfactual)
# --------------------------------------------------------------------------

def _programs(command):
    out = []
    for _op, text in cmdline.split_operators(command or ""):
        words = cmdline.argv(text)
        while words and _ENV_ASSIGN.match(words[0]):
            words = words[1:]
        if words:
            out.append(words)
    return out


def is_read(command):
    """True when the command only prints a file (cat/bat/Get-Content ...)."""
    progs = _programs(command)
    if not progs:
        return False
    first = progs[0]
    name = cmdline.prog_name(first[0])
    low = [w.lower() for w in first]
    if name in ("powershell", "pwsh") and "-command" in low:
        inner = _programs(" ".join(first[low.index("-command") + 1:]))
        return bool(inner) and cmdline.prog_name(inner[0][0]) in READ_PROGRAMS
    return name in READ_PROGRAMS


def benign_exit1(command):
    progs = _programs(command)
    if not progs:
        return False
    words = progs[-1]
    name = cmdline.prog_name(words[0])
    two = name + (" " + words[1] if len(words) > 1 else "")
    return name in hostcaps.BENIGN_EXIT1_PROGRAMS or two in hostcaps.BENIGN_EXIT1_PROGRAMS


def classify(item, host):
    """Host event, reachability and the text the host would show without TokenMe.

    item: {"tool", "command", "exit_code", "output"}. Returns {"event",
    "masked", "mode", "reachable", "reason", "visible"} where *mode* is the
    compressor mode ('success' or 'failure') and *visible* the host-capped
    baseline text.
    """
    command, out = item.get("command") or "", item.get("output") or ""
    code = item.get("exit_code")
    masked = cmdline.masked_exit(command)
    failed = code not in (0, None) and not (code == 1 and benign_exit1(command))
    event = hostcaps.FAILURE_EVENT if failed else hostcaps.SUCCESS_EVENT
    if failed:
        visible = out if len(out) <= hostcaps.FAILURE_EXCERPT_CHARS else (
            out[:hostcaps.FAILURE_EXCERPT_CHARS // 2] + out[-hostcaps.FAILURE_EXCERPT_CHARS // 2:])
    elif len(out) > hostcaps.INLINE_CAP_CHARS:
        visible = out[:hostcaps.PREVIEW_CHARS]
    else:
        visible = out
    res = {"event": event, "masked": masked, "mode": "failure" if (masked or failed) else
           "success", "visible": visible, "capped": visible is not out}
    if item.get("tool") not in SHELL_TOOLS:
        reason = "not_shell"
    elif failed:
        reason = "failure_event"          # exit != 0: no substitution (P1-1)
    elif not hostcaps.substitution_allowed(event, host):
        reason = "host_cannot_substitute"
    elif is_read(command):
        reason = "read"
    elif not out.strip():
        reason = "empty"
    elif len(out) > hostcaps.INLINE_CAP_CHARS:
        reason = "above_inline_cap"       # capped counterfactual (preview)
    else:
        reason = "reachable"
    res["reason"] = reason
    res["reachable"] = reason == "reachable"
    return res


# --------------------------------------------------------------------------
# Compressor adapters
# --------------------------------------------------------------------------

class PrototypeAdapter:
    """The frozen clean-room prototype, loaded in-process (no subprocess, no
    bytecode written into bench/_cleanroom). Its recall store goes to a
    private temp dir that close() removes."""
    name = "tokenme-proto"

    def __init__(self, path=PROTO):
        old = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location("tokenme_cleanroom_proto", path)
            self.mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = self.mod      # dataclasses need the module registered
            spec.loader.exec_module(self.mod)
        finally:
            sys.dont_write_bytecode = old
        self.home = tempfile.mkdtemp(prefix="tokenme-replay-")
        with open(path, "rb") as f:
            self.sha256 = hashlib.sha256(f.read()).hexdigest()

    def compress(self, text, command, exit_code):
        res = self.mod.compress(text, command, exit_code, home=self.home)
        return res.text if res.applied else text

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)


class IdentityAdapter:
    name = "identity"
    sha256 = None

    def compress(self, text, command, exit_code):
        return text

    def close(self):
        pass


# --------------------------------------------------------------------------
# Item scoring and the ceiling
# --------------------------------------------------------------------------

def price_weight(reads, first_price, cached_price):
    """USD per saved token over *reads* later requests (0 when never re-read)."""
    if reads <= 0:
        return 0.0
    return (float(first_price) + (reads - 1) * float(cached_price)) / 1e6


def score_item(item, host, adapter, counter=count_tokens):
    """Classify one item and, when reachable or capped, compress it."""
    c = classify(item, host)
    raw_tok, method = counter(item.get("output") or "")
    vis_tok = raw_tok if not c["capped"] else counter(c["visible"])[0]
    saved, out_tok = 0, vis_tok
    if c["reason"] in ("reachable", "above_inline_cap"):
        code = None if c["mode"] == "failure" else item.get("exit_code")
        out = adapter.compress(item["output"], item.get("command") or "", code)
        if out != item["output"] and len(out) <= hostcaps.INLINE_CAP_CHARS:
            out_tok = counter(out)[0]
            # a hook substitutes only when the model sees less (fail closed)
            saved = max(0, vis_tok - out_tok)
            if not saved:
                out_tok = vis_tok
    return dict(c, raw_tokens=raw_tok, visible_tokens=vis_tok, out_tokens=out_tok,
                saved_tokens=saved, method=method, visible=None)


def ceiling(sessions, host_prices=None):
    """Aggregate scored sessions into the per-stratum and overall ceiling.

    sessions: [{"id", "host", "stratum", "cost_usd", "items": [scored item +
    "reads", "first_price", "cached_price", "command", "output_sha"]}].
    Exact arithmetic on the given numbers; nothing is re-counted here.
    """
    strata = {}

    def bucket(name):
        return strata.setdefault(name, {
            "sessions": 0, "cost_usd": 0.0, "saved_usd": 0.0, "items": 0,
            "reachable_items": 0, "tool_output_tokens": 0, "reachable_raw_tokens": 0,
            "reachable_saved_tokens": 0, "repeat_tokens": 0, "streak_sessions": 0,
            "reasons": {}})

    for s in sessions:
        for name in ("all", s.get("stratum") or "unstratified"):
            b = bucket(name)
            b["sessions"] += 1
            b["cost_usd"] += float(s.get("cost_usd") or 0.0)
            seen = set()
            prev_fail = None
            had_streak = False
            for it in s["items"]:
                b["items"] += 1
                b["tool_output_tokens"] += it["visible_tokens"]
                b["reasons"][it["reason"]] = b["reasons"].get(it["reason"], 0) + 1
                key = (it.get("command"), it.get("output_sha"))
                if key in seen:
                    b["repeat_tokens"] += it["visible_tokens"]
                seen.add(key)
                failing = it["event"] == hostcaps.FAILURE_EVENT
                if failing and prev_fail == key:
                    had_streak = True
                prev_fail = key if failing else None
                if it["reachable"]:
                    b["reachable_items"] += 1
                    b["reachable_raw_tokens"] += it["visible_tokens"]
                    b["reachable_saved_tokens"] += it["saved_tokens"]
                b["saved_usd"] += it["saved_tokens"] * price_weight(
                    it.get("reads", 0), it.get("first_price", 0.0), it.get("cached_price", 0.0))
            b["streak_sessions"] += had_streak
    for b in strata.values():
        b["ceiling"] = b["saved_usd"] / b["cost_usd"] if b["cost_usd"] else None
        b["reachable_saving_pct"] = (100.0 * b["reachable_saved_tokens"] /
                                     b["reachable_raw_tokens"]
                                     if b["reachable_raw_tokens"] else None)
        b["repeat_share"] = (b["repeat_tokens"] / b["tool_output_tokens"]
                             if b["tool_output_tokens"] else None)
        b["streak_session_share"] = (b["streak_sessions"] / b["sessions"]
                                     if b["sessions"] else None)
    return strata


# --------------------------------------------------------------------------
# Transcript parsers
# --------------------------------------------------------------------------

def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _exit_from_error(text):
    m = re.search(r"[Ee]xit code (\d+)", text or "")
    return int(m.group(1)) if m else 1


def parse_claude(raw):
    """Shell items of a Claude Code transcript with their re-read counts.

    A result is re-read by every later assistant request (distinct
    message.id) until a compact_boundary.
    """
    uses, items, events = {}, [], []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("isSidechain"):
            continue
        if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            events.append(("compact", None))
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            events.append(("request", msg.get("id") or rec.get("requestId") or rec.get("uuid")))
            for b in msg.get("content") or ():
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    uses[b.get("id")] = (b.get("name"), (b.get("input") or {}).get("command"))
        elif msg.get("role") == "user" and isinstance(msg.get("content"), list):
            for b in msg["content"]:
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                name, command = uses.get(b.get("tool_use_id"), (None, None))
                text = _text_of(b.get("content"))
                err = bool(b.get("is_error"))
                items.append({"tool": name, "command": command or "", "output": text,
                              "exit_code": _exit_from_error(text) if err else 0})
                events.append(("item", len(items) - 1))
    _reads_from_events(items, events)
    return items


def _reads_from_events(items, events):
    open_items = []
    seen_req = set()
    for kind, val in events:
        if kind == "item":
            open_items.append(val)
            items[val]["reads"] = 0
        elif kind == "compact":
            open_items = []
        elif kind == "request" and val not in seen_req:
            seen_req.add(val)
            for i in open_items:
                items[i]["reads"] += 1


def parse_codex(raw):
    """Shell items of a Codex `exec --json` stream. reads ~ later model items."""
    items, events = [], []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line.lstrip("﻿"))
        except ValueError:
            continue
        item = ev.get("item") if isinstance(ev, dict) else None
        if not isinstance(item, dict) or ev.get("type") != "item.completed":
            continue
        kind = item.get("type")
        if kind in ("agent_message", "command_execution", "file_change", "mcp_tool_call",
                    "reasoning"):
            events.append(("request", item.get("id")))
        if kind == "command_execution":
            items.append({"tool": "command_execution", "command": item.get("command") or "",
                          "output": item.get("aggregated_output") or "",
                          "exit_code": item.get("exit_code")})
            events.append(("item", len(items) - 1))
    # the item's own completion is not a later read
    _reads_from_events(items, events)
    return items


# --------------------------------------------------------------------------
# Session discovery
# --------------------------------------------------------------------------

def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _manifest_strata(path):
    """{task id: stratum} from the nearest manifest.json above *path*."""
    d = os.path.dirname(os.path.abspath(path))
    for _ in range(5):
        m = _load_json(os.path.join(d, "manifest.json"))
        if isinstance(m, dict) and isinstance(m.get("tasks"), list):
            return {t.get("id"): t.get("stratum") for t in m["tasks"] if isinstance(t, dict)}, m
        d = os.path.dirname(d)
    return {}, None


def discover(paths):
    """[(path, host, stratum, model)] for every session file under *paths*."""
    found = []
    for root in paths:
        cands = [root] if os.path.isfile(root) else [
            os.path.join(dp, f) for dp, _dn, fn in os.walk(root) for f in fn
            if f in ("usage.jsonl", "transcript.jsonl", "codex.jsonl")]
        for p in sorted(cands):
            res = _load_json(os.path.join(os.path.dirname(p), "result.json")) or {}
            name = os.path.basename(p)
            host = res.get("host") or ("claude-code" if name == "transcript.jsonl" else "codex")
            strata, manifest = _manifest_strata(p)
            task = res.get("task") or os.path.basename(os.path.dirname(p))
            # no recorded stratum: group by the task id's prefix, labelled as such
            stratum = res.get("stratum") or strata.get(task) or (
                "prefix:%s" % task.split("_")[0] if "_" in task else "unstratified")
            model = res.get("model") or (manifest or {}).get("model")
            found.append((p, host, stratum, model))
    return found


def session_cost(raw, host, model, date, table=None):
    from tokenme import pricing, provider
    if host == "claude-code":
        led = provider.parse_claude_transcript_ledger(raw)
        usd, _src, _unknown = pricing.ledger_cost(led, date, table)
        models = sorted((led.get("by_model") or {}).keys())
        return usd, (models[0] if models else model)
    led = provider.parse_codex_jsonl_ledger(raw, model=model)
    usd, _src = pricing.cost(led, model, date, table)
    return usd, model


def prices(model, host, date, table=None):
    from tokenme import pricing
    row, _note = pricing.lookup(model, date, table)
    if row is None:
        return None, None
    return float(row[FIRST_READ[host]]), float(row["cached_input"])


def replay_session(path, host, stratum, model, adapter, date, counter=count_tokens,
                   table=None):
    with open(path, "rb") as f:
        raw = f.read()
    parsed = parse_claude(raw) if host == "claude-code" else parse_codex(raw)
    cost, model = session_cost(raw, host, model, date, table)
    first, cached = prices(model, host, date, table) if model else (None, None)
    items = []
    for it in parsed:
        extra = dict(command=it["command"], reads=it.get("reads", 0),
                     output_sha=hashlib.sha256((it["output"] or "").encode("utf-8")).hexdigest(),
                     first_price=first or 0.0, cached_price=cached or 0.0)
        s = dict(score_item(it, host, adapter, counter), **extra)
        if host == "codex":
            # offline counterfactual: the Claude Code contract on the same item
            s["counterfactual"] = dict(score_item(it, "claude-code", adapter, counter),
                                       **extra)
        items.append(s)
    return {"id": os.path.relpath(path).replace(os.sep, "/") if not os.path.isabs(path)
            else path, "host": host, "stratum": stratum, "model": model,
            "cost_usd": cost or 0.0, "priced": cost is not None and first is not None,
            "items": items}


def offline_counterfactual(sessions):
    """Codex sessions scored under the Claude Code contract (descriptive only)."""
    return [dict(s, items=[it.get("counterfactual", it) for it in s["items"]])
            for s in sessions]


# --------------------------------------------------------------------------
# h2h corpus check
# --------------------------------------------------------------------------

def h2h_items():
    manifest = _load_json(os.path.join(H2H, "corpus", "manifest.json")) or []
    rows = [r for r in _load_json(os.path.join(H2H, "results_final.json")) or []
            if r.get("adapter") == "tokenme-proto"]
    return manifest, {r["id"]: r for r in rows}


def h2h_check(live=False):
    """The reachable-subset saving on the h2h corpus.

    'spec' applies classify() (shell only, success or masked exit, not a
    read, inline). 'synthesis' is the 10-item selection behind the plan's
    25.4%: it also holds python_traceback (exit 1, a failure event) and
    verbose_prose (not a shell result), and pip_list_json, whose corpus file
    is not in bench/_cleanroom. Recorded numbers come from results_final.json;
    live=True re-runs the prototype on the corpus files that exist.
    """
    manifest, rec = h2h_items()
    kinds = {m["id"]: m for m in manifest}
    spec_ids, rows = [], []
    adapter = PrototypeAdapter() if live else None
    try:
        for rid, r in rec.items():
            m = kinds.get(rid)
            item = {"tool": "Bash" if (m and m["kind"] != "prose") else "prose",
                    "command": (m or {}).get("command", ""),
                    "exit_code": (m or {}).get("exit", 0),
                    "output": None}
            path = os.path.join(H2H, "corpus", rid + ".txt")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    item["output"] = f.read()
            row = {"id": rid, "raw_tok": r["raw_tok"], "out_tok": r["out_tok"],
                   "in_manifest": m is not None, "corpus_file": item["output"] is not None}
            if item["output"] is not None and m is not None:
                c = classify(item, "claude-code")
                row["reason"] = c["reason"]
                if c["reachable"]:
                    spec_ids.append(rid)
                if adapter and c["reachable"]:
                    code = None if c["mode"] == "failure" else item["exit_code"]
                    out = adapter.compress(item["output"], item["command"], code)
                    row["live_raw_tok"], row["method"] = count_tokens(item["output"])
                    row["live_out_tok"] = count_tokens(out)[0]
            else:
                row["reason"] = "no corpus file" if m is None else "missing"
            rows.append(row)
    finally:
        if adapter:
            adapter.close()

    def pct(ids, raw_key="raw_tok", out_key="out_tok"):
        sel = [r for r in rows if r["id"] in ids and raw_key in r]
        raw = sum(r[raw_key] for r in sel)
        out = sum(r[out_key] for r in sel)
        return {"items": len(sel), "raw_tokens": raw, "saved_tokens": raw - out,
                "saving_pct": round(100.0 * (raw - out) / raw, 2) if raw else None}

    synthesis = ("pytest_fail_masked", "cargo_test_pass", "git_log_stat", "git_status",
                 "rg_search", "ls_listing", "python_traceback", "pip_list_json",
                 "git_diff_ts", "verbose_prose")
    out = {"spec_rule": dict(pct(spec_ids), ids=sorted(spec_ids)),
           "synthesis_selection": dict(pct(synthesis), ids=list(synthesis)),
           "all_items": pct([r["id"] for r in rows if r["id"] != "verbose_prose"]),
           "rows": rows}
    if live:
        out["spec_rule_live"] = pct(spec_ids, "live_raw_tok", "live_out_tok")
    return out


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def run(paths, host="auto", model=None, date=None, adapter=None):
    date = date or _dt.date.today().isoformat()
    own = adapter is None
    adapter = adapter or PrototypeAdapter()
    try:
        sessions = []
        for path, h, stratum, m in discover(paths):
            if host != "auto":
                h = host
            sessions.append(replay_session(path, h, stratum, model or m, adapter, date))
    finally:
        if own:
            adapter.close()
    by_host = {}
    for s in sessions:
        by_host.setdefault(s["host"], []).append(s)
    report = {"generated_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "price_date": date, "adapter": adapter.name, "adapter_sha256": adapter.sha256,
              "hosts": {}}
    for h, ss in sorted(by_host.items()):
        entry = {"sessions": len(ss), "unpriced_sessions": sum(not s["priced"] for s in ss),
                 "strata": ceiling(ss)}
        if h == "codex":
            entry["offline_counterfactual"] = ceiling(offline_counterfactual(ss))
            entry["reads_basis"] = "approximated from later model-produced items"
        else:
            entry["reads_basis"] = "later assistant requests until compaction"
        report["hosts"][h] = entry
    report["decision"] = decide(report)
    return report


def decide(report):
    """The pre-declared P2-6 rules, applied to Claude Code pilot/dev sessions."""
    cc = report["hosts"].get("claude-code")
    n = cc["sessions"] if cc else 0
    ceil = cc["strata"]["all"]["ceiling"] if cc else None
    if n < DECISION_MIN_TRANSCRIPTS:
        status = ("not evaluable: %d Claude Code pilot/dev transcript(s), the rule needs %d"
                  % (n, DECISION_MIN_TRANSCRIPTS))
        cc_compress = "undecided"
    elif ceil is not None and ceil >= DECISION_CEILING:
        status, cc_compress = "ceiling %.2f%% >= 2%%" % (100 * ceil), "schedule in P4-2"
    else:
        status = "ceiling %.2f%% < 2%%" % (100 * (ceil or 0))
        cc_compress = "drop; ship compression opt-in as 'context relief' (offline evidence only)"
    allh = [e["strata"]["all"] for e in report["hosts"].values()]
    tot_tok = sum(a["tool_output_tokens"] for a in allh)
    rep = sum(a["repeat_tokens"] for a in allh)
    sess = sum(a["sessions"] for a in allh)
    streak = sum(a["streak_sessions"] for a in allh)
    return {"cc_compress": cc_compress, "status": status,
            "dedup_reconsider": bool(tot_tok and rep / tot_tok >= REPEAT_THRESHOLD),
            "nudge_reconsider": bool(sess and streak / sess >= STREAK_THRESHOLD),
            "repeat_share": rep / tot_tok if tot_tok else None,
            "streak_session_share": streak / sess if sess else None}


def _p(v, digits=2):
    return "n/a" if v is None else "%.*f%%" % (digits, 100 * v)


def render_h2h(h2h):
    spec, syn = h2h["spec_rule"], h2h["synthesis_selection"]
    live = h2h.get("spec_rule_live")
    lines = ["## h2h corpus check (bench/_cleanroom, offline)", "",
             "Reachable-subset saving of the clean-room prototype on the frozen h2h corpus "
             "(o200k tokens from `results_final.json`).", "",
             "| selection | items | raw tokens | saved | saving |", "|---|---:|---:|---:|---:|",
             "| all non-prose items | %d | %d | %d | %.2f%% |" % (
                 h2h["all_items"]["items"], h2h["all_items"]["raw_tokens"],
                 h2h["all_items"]["saved_tokens"], h2h["all_items"]["saving_pct"]),
             "| spec rule (`classify`) | %d | %d | %d | %.2f%% |" % (
                 spec["items"], spec["raw_tokens"], spec["saved_tokens"], spec["saving_pct"]),
             "| plan synthesis selection | %d | %d | %d | %.2f%% |" % (
                 syn["items"], syn["raw_tokens"], syn["saved_tokens"], syn["saving_pct"])]
    if live:
        lines.append("| spec rule, prototype re-run live | %d | %d | %d | %.2f%% |" % (
            live["items"], live["raw_tokens"], live["saved_tokens"], live["saving_pct"]))
    lines += ["", "The plan's 25.4%% on 10 items reproduces only with the synthesis selection. "
              "That selection holds `python_traceback` (exit 1: a failure event the host "
              "never lets a hook rewrite), `verbose_prose` (not a shell result) and "
              "`pip_list_json` (its corpus file is not in bench/_cleanroom). Under the "
              "rules in this file (shell only, success or masked exit, not a read, inline) "
              "the subset is %d items (%s) and saves %.2f%%. Neither figure is a held-out "
              "number: the corpus was built alongside the prototype." % (
                  spec["items"], ", ".join(spec["ids"]), spec["saving_pct"]), ""]
    return lines


def render_md(report, sources, h2h=None):
    lines = ["# Replay ceiling (P2-6)", "",
             "Generated by `bench/replay.py run` on %s from local recorded sessions; "
             "no model call was made. Prices: `tokenme/data/price_table.json` as of %s. "
             "Compressor: %s (sha256 %s)." % (report["generated_utc"], report["price_date"],
                                              report["adapter"],
                                              (report["adapter_sha256"] or "-")[:12]),
             "", "Sources: " + ", ".join("`%s`" % s for s in sources), "",
             "## Decision rule (pre-declared)", "",
             "- cc_compress: **%s** (%s)." % (report["decision"]["cc_compress"],
                                             report["decision"]["status"]),
             "- Exact-repeat share of tool-output tokens: %s (dedup reconsidered at >= 1%%: %s)."
             % (_p(report["decision"]["repeat_share"]),
                "yes" if report["decision"]["dedup_reconsider"] else "no"),
             "- Sessions with an identical-failure streak: %s (nudge reconsidered at >= 5%%: %s)."
             % (_p(report["decision"]["streak_session_share"]),
                "yes" if report["decision"]["nudge_reconsider"] else "no"), ""]
    for host, e in sorted(report["hosts"].items()):
        lines += ["## %s: %d session(s)" % (host, e["sessions"]), "",
                  "Re-reads: %s. Unpriced sessions: %d." % (e["reads_basis"],
                                                            e["unpriced_sessions"]), ""]
        tables = [("host contract", e["strata"])]
        if "offline_counterfactual" in e:
            lines += ["Codex cannot substitute tool output (hostcaps.CODEX_SUBSTITUTION is "
                      "False), so its host-contract ceiling is 0 by construction. The second "
                      "table is an offline counterfactual only, and is not reachable today.", ""]
            tables.append(("offline counterfactual (not reachable)",
                           e["offline_counterfactual"]))
        for title, strata in tables:
            lines += ["### " + title, "",
                      "| stratum | sessions | items | reachable | reachable saving | "
                      "ceiling (of cost) | repeat share | streak sessions |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|"]
            for name in sorted(strata, key=lambda k: (k != "all", k)):
                b = strata[name]
                lines.append("| %s | %d | %d | %d | %s | %s | %s | %d |" % (
                    name, b["sessions"], b["items"], b["reachable_items"],
                    "n/a" if b["reachable_saving_pct"] is None
                    else "%.1f%%" % b["reachable_saving_pct"],
                    _p(b["ceiling"], 3), _p(b["repeat_share"]), b["streak_sessions"]))
            reasons = strata["all"]["reasons"]
            lines += ["", "Item classes (all): " + ", ".join(
                "%s %d" % (k, v) for k, v in sorted(reasons.items())), ""]
    if h2h:
        lines += render_h2h(h2h)
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("paths", nargs="+")
    r.add_argument("--host", default="auto", choices=("auto", "claude-code", "codex"))
    r.add_argument("--model")
    r.add_argument("--price-date")
    r.add_argument("--json")
    r.add_argument("--md")
    r.add_argument("--with-h2h", action="store_true",
                   help="append the h2h corpus check to the Markdown report")
    h = sub.add_parser("h2h")
    h.add_argument("--live", action="store_true",
                   help="re-run the prototype on the corpus (needs the o200k BPE cached "
                        "for numbers comparable with results_final.json)")
    args = ap.parse_args(argv)
    if args.cmd == "h2h":
        out = h2h_check(live=args.live)
        out.pop("rows")
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    if args.cmd != "run":
        ap.print_help()
        return 2
    report = run(args.paths, args.host, args.model, args.price_date)
    srcs = [os.path.relpath(p, CODE_ROOT).replace(os.sep, "/") for p in args.paths]
    report["sources"] = srcs
    h2h = None
    if args.with_h2h:
        h2h = h2h_check(live=True)
        report["h2h"] = {k: v for k, v in h2h.items() if k != "rows"}
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump(report, f, indent=2, sort_keys=True)
            f.write("\n")
    if args.md:
        with open(args.md, "w", encoding="utf-8", newline="\n") as f:
            f.write(render_md(report, srcs, h2h))
    print(json.dumps({"decision": report["decision"],
                      "sessions": {h: e["sessions"] for h, e in report["hosts"].items()}},
                     indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
