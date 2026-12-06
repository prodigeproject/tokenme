"""Activation probes (P2-4): did this cell's arm actually run?

A probe reads only what a cell left behind (its attempt directory): the host
transcript (Claude Code transcript.jsonl, Codex usage.jsonl), prompt.md,
the workspace and post/<file> captured after the session. Kinds:

  policy_marker     the TokenMe policy marker of the arm's injection id
                    appears in the transcript (Codex: in the workspace's
                    AGENTS.md, which proves delivery, not reading)
  transcript_regex  a regex anywhere in the transcript
  bash_prefix       at least min_count shell commands start with a prefix
                    (a PreToolUse rewrite such as `rtk git log` reached the
                    session)
  output_regex      a regex in a shell tool result
  prompt_sha        prompt.md contains the injected text
  post_cell_regex   post/<file> matches and its first group, as a number, is
                    greater than min_value (e.g. `rtk gain` saved > 0)

A cell is activated when every probe passes. Gates (armlib.THRESHOLDS):
a shipped competitor needs >= 90% of its cells activated before any
comparative statement, otherwise it is labelled 'not functional in this
setup' and not ranked; a TokenMe treatment arm needs >= 99% (KPI).

simulate() writes the evidence a probe looks for into a MOCK cell, so the
whole wiring path runs without a host. It is a dry run of this code, never
evidence about a host.
"""
from __future__ import annotations

import glob
import json
import os
import re

NOT_FUNCTIONAL = "not functional in this setup"


def _transcript(adir, raw_name):
    path = os.path.join(adir, raw_name)
    if not os.path.isfile(path):
        return b""
    with open(path, "rb") as f:
        return f.read()


def _records(raw):
    for line in raw.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            yield rec


def shell_calls(raw):
    """[(command, output)] for every shell call in a Claude or Codex transcript."""
    uses, out = {}, []
    for rec in _records(raw):
        item = rec.get("item")
        if isinstance(item, dict) and item.get("type") == "command_execution" and \
                rec.get("type") == "item.completed":
            out.append((item.get("command") or "", item.get("aggregated_output") or ""))
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            continue
        for b in msg["content"]:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "Bash":
                uses[b.get("id")] = (b.get("input") or {}).get("command") or ""
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in uses:
                c = b.get("content")
                text = c if isinstance(c, str) else "\n".join(
                    x.get("text", "") for x in c or () if isinstance(x, dict))
                out.append((uses[b["tool_use_id"]], text))
    return out


def _strip_wrapper(command):
    """`cd x && rtk git log` -> 'rtk git log' (the first real segment)."""
    from tokenme import cmdline
    for _op, text in cmdline.split_operators(command or ""):
        words = cmdline.argv(text)
        if words and cmdline.prog_name(words[0]) not in cmdline.NOISE_PROGRAMS:
            return text.strip()
    return (command or "").strip()


def run_probe(probe, arm, adir, raw_name, context=None):
    """{'kind', 'ok', 'detail'} for one probe on one attempt directory."""
    raw = _transcript(adir, raw_name)
    text = raw.decode("utf-8", "replace")
    kind = probe["kind"]
    ok, detail = False, ""
    if kind == "policy_marker":
        from tokenme import policy
        pid = (arm.get("injection") or {}).get("id")
        mark = policy.marker(pid) if pid in policy.POLICY_IDS else None
        n = text.count(mark) if mark else 0
        where = "transcript"
        if not n and mark:
            agents = os.path.join(adir, "workspace", "AGENTS.md")
            if os.path.isfile(agents):
                with open(agents, encoding="utf-8", errors="replace") as f:
                    n = f.read().count(mark)
                where = "AGENTS.md"
        ok = n >= probe.get("min_count", 1)
        detail = "%d x %s in %s" % (n, mark, where)
    elif kind == "transcript_regex":
        n = len(re.findall(probe["pattern"], text, re.M))
        ok, detail = n >= probe.get("min_count", 1), "%d match(es)" % n
    elif kind == "bash_prefix":
        calls = shell_calls(raw)
        n = sum(1 for c, _ in calls if _strip_wrapper(c).startswith(probe["prefix"]))
        ok = n >= probe.get("min_count", 1)
        detail = "%d of %d shell call(s) start with %r" % (n, len(calls), probe["prefix"])
    elif kind == "output_regex":
        rx = re.compile(probe["pattern"], re.M)
        n = sum(1 for _, o in shell_calls(raw) if rx.search(o))
        ok, detail = n >= probe.get("min_count", 1), "%d result(s) match" % n
    elif kind == "prompt_sha":
        want = (context or {}).get("injected_text") or ""
        path = os.path.join(adir, "prompt.md")
        have = ""
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                have = f.read()
        ok = bool(want) and want in have
        detail = "injected text %s in prompt.md" % ("found" if ok else "missing")
    elif kind == "post_cell_regex":
        path = os.path.join(adir, "post", probe["file"])
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                m = re.search(probe["pattern"], f.read(), re.M)
            if m:
                try:
                    value = float((m.group(1) if m.groups() else m.group(0)).replace(",", ""))
                except ValueError:
                    value = None
                ok = value is not None and value > probe.get("min_value", 0)
                detail = "value %s" % value
            else:
                detail = "no match in post/%s" % probe["file"]
        else:
            detail = "post/%s missing" % probe["file"]
    else:
        detail = "unknown probe kind"
    return {"kind": kind, "ok": bool(ok), "detail": detail,
            "verified": probe.get("verified", True)}


def probe(arm, adir, raw_name, context=None):
    """{'activated': True/False (None without probes), 'probes': [...]}."""
    probes = (arm.get("activation") or {}).get("probes") or []
    if not probes:
        return {"activated": None, "probes": []}
    res = [run_probe(p, arm, adir, raw_name, context) for p in probes]
    return {"activated": all(r["ok"] for r in res), "probes": res}


def rates(records, arms):
    """Per-arm activation over terminal attempts, with the P2-4 gate status."""
    out = {}
    by_id = {a["id"]: a for a in arms}
    for r in records:
        if r.get("kind") != "attempt" or not r.get("terminal"):
            continue
        a = by_id.get(r.get("arm"), {})
        e = out.setdefault(r["arm"], {"cells": 0, "activated": 0, "unprobed": 0,
                                      "kind": a.get("kind"),
                                      "threshold": (a.get("activation") or {}).get(
                                          "threshold")})
        e["cells"] += 1
        if r.get("activated") is None:
            e["unprobed"] += 1
        elif r.get("activated"):
            e["activated"] += 1
    for arm_id, e in out.items():
        probed = e["cells"] - e["unprobed"]
        e["rate"] = e["activated"] / probed if probed else None
        thr = e["threshold"]
        if e["kind"] == "baseline" or thr is None:
            e["status"] = "n/a (no probe)"
        elif e["rate"] is not None and e["rate"] >= thr:
            e["status"] = "functional" if e["kind"] == "competitor" else "meets KPI"
        else:
            e["status"] = NOT_FUNCTIONAL if e["kind"] == "competitor" else "below KPI"
        e["rankable"] = e["kind"] != "competitor" or e["status"] == "functional"
    return out


# --------------------------------------------------------------------------
# MOCK evidence (dry run only)
# --------------------------------------------------------------------------

def _latest(pattern):
    found = sorted(glob.glob(pattern), key=lambda p: (os.path.getmtime(p), p))
    return found[-1] if found else None


def simulate(arm, host_name, adir, workspace):
    """Write what each probe of *arm* looks for into a MOCK cell.

    Returns bytes to append to the mock's stdout (Codex JSONL) or b''.
    """
    lines = []
    for i, p in enumerate((arm.get("activation") or {}).get("probes") or []):
        kind = p["kind"]
        if kind == "policy_marker":
            from tokenme import policy
            pid = (arm.get("injection") or {}).get("id")
            if host_name == "claude-code" and pid in policy.POLICY_IDS:
                lines.append({"type": "user", "isMeta": True, "message": {
                    "role": "user", "content": "<system-reminder>\nSessionStart hook "
                    "additional context: " + policy.text(pid) + "\n</system-reminder>"}})
        elif kind == "transcript_regex":
            lines.append({"type": "user", "isMeta": True,
                          "message": {"role": "user", "content": p.get("example", "")}})
        elif kind in ("bash_prefix", "output_regex"):
            cmd = (p.get("prefix") or "") + "git diff"
            out = p.get("example", "") if kind == "output_regex" else "mock output"
            if host_name == "codex":
                lines.append({"type": "item.completed", "item": {
                    "id": "mock_probe_%d" % i, "type": "command_execution", "command": cmd,
                    "aggregated_output": out, "exit_code": 0}})
            else:
                tid = "toolu_mock_probe_%d" % i
                lines.append({"type": "assistant", "message": {
                    "id": "msg_mock_probe_%d" % i, "role": "assistant", "content": [
                        {"type": "tool_use", "id": tid, "name": "Bash",
                         "input": {"command": cmd}}]}})
                lines.append({"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": out}]}})
        elif kind == "post_cell_regex":
            os.makedirs(os.path.join(adir, "post"), exist_ok=True)
            with open(os.path.join(adir, "post", p["file"]), "w", encoding="utf-8") as f:
                f.write(p.get("example", "") + "\n")
    if not lines:
        return b""
    data = "".join(json.dumps(x) + "\n" for x in lines).encode("utf-8")
    if host_name == "codex":
        return data
    path = _latest(os.path.join(adir, "claude-config", "projects", "*", "*.jsonl"))
    if path:
        with open(path, "ab") as f:
            f.write(data)
    return b""
