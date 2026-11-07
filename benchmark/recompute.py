#!/usr/bin/env python3
"""Independent recompute of every benchmark run directory (P0-8).

This script does not import tokenme. It has its own reader for the Codex
`usage.jsonl` event stream: it sums the `usage` object of every
`turn.completed` event and counts `command_execution` items, so a bug in
TokenMe's own accounting cannot hide in the published numbers.

Modes:

  python benchmark/recompute.py --all --out benchmark/history
      Walk every benchmark/**/runs*/ directory, recompute per-cell and
      per-arm totals, raise integrity flags and write RUN_HISTORY.json and
      RUN_HISTORY.md. Batches listed in an earlier RUN_HISTORY.json that are
      not on this disk are carried over as `not_on_disk` with a reason, so
      the census never silently shrinks.

  python benchmark/recompute.py --check CLAIMS.md
      Recompute every `reproduced` row of the claims ledger. Token counts
      must match exactly and percentages within 0.01pp. Rows whose raw run
      is not on this disk are checked against the committed census.

Integrity flags:

  usage_rewritten_after_result  usage.jsonl is newer than result.json by more
                                than REWRITE_SLACK_S (a second writer touched
                                the cell after the runner finished it).
  result_total_mismatch         result.json's usage.total_tokens differs from
                                the recount of usage.jsonl.
  manifest_cells_mismatch       manifest.json's arms x tasks differ from the
                                cells on disk.
  mixed_invocation              cells of one run came from more than one
                                runner invocation (different temp roots).
  missing_cells                 an arm lacks a task that another arm (or the
                                manifest) has.
  no_turn_completed             a cell has no turn.completed event (failed
                                or aborted session; counted as 0 tokens).
  malformed_lines               a usage.jsonl line is not valid JSON.
  no_result_json                a cell has usage.jsonl but no readable
                                result.json (the runner never finished it).
  nested_run                    a run directory contains another run (its own
                                manifest.json); its arms are listed as
                                `<sub>/<arm>`.

mtime-based flags are only meaningful on the disk the runner wrote to: a git
checkout resets mtimes. Estimated cost uses the formula quoted by the
historic reports (fresh x $0.20 + cached x $0.02 + output x $1.20 per MTok);
the price sheet itself is not in the repository, so it is an estimate, not
a bill.

Exit codes: 0 ok, 1 check failed, 2 usage error. Python 3.8+, stdlib only.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import random
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCHEMA = 1
NORMAL_ARM = "baseline"
REWRITE_SLACK_S = 5.0
SKIP_DIRS = ("workspace", ".pytest_cache", "__pycache__", "template", "mechanism_template")
CELL_FILES = ("usage.jsonl", "result.json")
PRICE_PER_TOKEN = {"fresh": 0.20e-6, "cached": 0.02e-6, "output": 1.20e-6}
# A seeded bootstrap depends on the order of its inputs. provider_total/run.py
# (seed 17) iterates tasks sorted by id; the 2026-11-03 audit (seed 12345)
# iterated them in this report order. Both are reproduced exactly.
CASE_ORDER = ("prose_release", "prose_security", "prose_api", "prose_arch",
              "rtk_errors", "rtk_redact", "rtk_routes",
              "pony_strip_version", "pony_csv_column", "pony_dedupe")
TOKEN_FIELDS = ("total", "input", "cached_input", "fresh_input", "cache_write_input",
                "output", "reasoning")
COUNT_FIELDS = ("turns", "commands", "command_output_chars", "nonzero_exit_commands",
                "passed", "malformed_lines")
# redact.py replaces command output with this marker; the length survives.
REDACTED_OUTPUT = re.compile(r"^<redacted workspace content: (\d+) chars")


# --------------------------------------------------------------------------
# Raw readers
# --------------------------------------------------------------------------

def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def output_chars(text):
    """Length of a command's aggregated_output, also through redaction."""
    if not isinstance(text, str):
        return 0
    m = REDACTED_OUTPUT.match(text)
    return int(m.group(1)) if m else len(text)


def parse_usage(path):
    """Own turn.completed parser. Returns the cell's raw counters."""
    c = {"input": 0, "cached_input": 0, "cache_write_input": 0, "output": 0,
         "reasoning": 0, "turns": 0, "commands": 0, "command_output_chars": 0,
         "largest_command_output": 0, "nonzero_exit_commands": 0,
         "malformed_lines": 0, "turn_failed": 0}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                c["malformed_lines"] += 1
                continue
            if not isinstance(event, dict):
                c["malformed_lines"] += 1
                continue
            kind = event.get("type")
            if kind == "turn.completed":
                usage = event.get("usage") or {}
                c["turns"] += 1
                c["input"] += _int(usage.get("input_tokens"))
                c["cached_input"] += _int(usage.get("cached_input_tokens"))
                c["cache_write_input"] += _int(usage.get("cache_write_input_tokens"))
                c["output"] += _int(usage.get("output_tokens"))
                c["reasoning"] += _int(usage.get("reasoning_output_tokens"))
            elif kind == "turn.failed":
                c["turn_failed"] += 1
            item = event.get("item")
            if (kind == "item.completed" and isinstance(item, dict)
                    and item.get("type") == "command_execution"):
                n = output_chars(item.get("aggregated_output"))
                c["commands"] += 1
                c["command_output_chars"] += n
                c["largest_command_output"] = max(c["largest_command_output"], n)
                code = item.get("exit_code")
                if code not in (0, None):
                    c["nonzero_exit_commands"] += 1
    c["total"] = c["input"] + c["output"]
    c["fresh_input"] = c["input"] - c["cached_input"]
    return c


def est_cost(fresh, cached, output):
    return (fresh * PRICE_PER_TOKEN["fresh"] + cached * PRICE_PER_TOKEN["cached"]
            + output * PRICE_PER_TOKEN["output"])


def _utc(ts):
    stamp = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def invocation_id(run_path, arm, task):
    """Runner invocation of a cell: the basename of the run root it used.

    The runner records the scored workspace (`<root>/<arm>/<task>` or
    `<artifact>/workspace`) in result.json quality.run. Different roots in
    one batch mean different invocations wrote into the same directory.
    """
    if not isinstance(run_path, str) or not run_path:
        return None
    p = run_path.replace("\\", "/").rstrip("/")
    if p.endswith("/workspace"):
        p = p[: -len("/workspace")]
    suffix = "/" + arm + "/" + task
    if p.endswith(suffix):
        p = p[: -len(suffix)]
    return p.rsplit("/", 1)[-1] or None


def read_cell(cell_dir, arm, task):
    cell = {"task": task}
    usage_path = os.path.join(cell_dir, "usage.jsonl")
    result_path = os.path.join(cell_dir, "result.json")
    flags = []
    if os.path.isfile(usage_path):
        cell.update(parse_usage(usage_path))
        cell["usage_mtime"] = os.path.getmtime(usage_path)
        if cell["turns"] == 0:
            flags.append(("no_turn_completed",
                          "no turn.completed event (%d turn.failed)" % cell["turn_failed"]))
        if cell["malformed_lines"]:
            flags.append(("malformed_lines", "%d malformed line(s)" % cell["malformed_lines"]))
    else:
        cell.update({k: 0 for k in TOKEN_FIELDS + COUNT_FIELDS})
        cell["largest_command_output"] = 0
        flags.append(("no_turn_completed", "usage.jsonl missing"))
    cell["est_cost_usd"] = est_cost(cell["fresh_input"], cell["cached_input"], cell["output"])
    result = _read_json(result_path) if os.path.isfile(result_path) else None
    cell["invocation"] = None
    if result is None:
        flags.append(("no_result_json", "result.json missing or unreadable"))
    if isinstance(result, dict):
        cell["result_mtime"] = os.path.getmtime(result_path)
        recorded = (result.get("usage") or {}).get("total_tokens")
        if recorded is not None and _int(recorded) != cell["total"]:
            flags.append(("result_total_mismatch",
                          "result.json total_tokens %d, usage.jsonl recount %d"
                          % (_int(recorded), cell["total"])))
        cell["result_total"] = None if recorded is None else _int(recorded)
        cell["invocation"] = invocation_id((result.get("quality") or {}).get("run"), arm, task)
        if "usage_mtime" in cell:
            lag = cell["usage_mtime"] - cell["result_mtime"]
            if lag > REWRITE_SLACK_S:
                flags.append(("usage_rewritten_after_result",
                              "usage.jsonl written %.0f s after result.json" % lag))
    score = _read_json(os.path.join(cell_dir, "score.json"))
    passed = None
    if isinstance(score, dict) and "passed" in score:
        passed = _int(score.get("passed"))
    elif isinstance(result, dict) and isinstance(result.get("quality"), dict):
        if "passed" in result["quality"]:
            passed = _int(result["quality"].get("passed"))
    cell["passed"] = passed
    route = _read_json(os.path.join(cell_dir, "route.json"))
    sha = None
    if isinstance(route, dict):
        sha = route.get("skill_sha256")
    if sha is None and isinstance(result, dict):
        sha = (result.get("instructions") or {}).get("skill_sha256")
    cell["skill_sha256"] = sha
    cell["flags"] = flags
    return cell


def policy_sha256(cells):
    """sha256 of the lines `<case>:<skill_sha256>` (cases sorted), no final newline.

    This is the definition CLAIMS.md uses. None when no cell recorded a policy.
    """
    pairs = sorted("%s:%s" % (task, c["skill_sha256"])
                   for task, c in cells.items() if c.get("skill_sha256"))
    if not pairs:
        return None
    return hashlib.sha256("\n".join(pairs).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Batch discovery and census
# --------------------------------------------------------------------------

def find_batches(bench_root):
    """Every directory named runs* under bench_root (not inside a workspace)."""
    found = []
    for dirpath, dirnames, _ in os.walk(bench_root):
        keep = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS or d.startswith("."):
                continue
            if d.startswith("runs"):
                found.append(os.path.join(dirpath, d))
            else:
                keep.append(d)
        dirnames[:] = keep  # a runs* dir is walked by read_batch, not here
    return sorted(found, key=lambda p: _rel(p, bench_root))


def _rel(path, base):
    return os.path.relpath(path, base).replace(os.sep, "/")


def _cell_dirs(batch_dir):
    """(arm, task, dir, scope) for every cell; scope is the nested run or ''."""
    nested = set()
    cells = []
    for dirpath, dirnames, filenames in os.walk(batch_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        rel = _rel(dirpath, batch_dir)
        if rel != "." and "manifest.json" in filenames:
            nested.add(rel)
        if any(f in filenames for f in CELL_FILES) and rel != ".":
            parts = rel.split("/")
            if len(parts) < 2:
                continue
            arm = "/".join(parts[:-1])
            scope = ""
            for n in nested:
                if arm == n or arm.startswith(n + "/"):
                    scope = n
            cells.append((arm, parts[-1], dirpath, scope))
            dirnames[:] = []
    return cells, sorted(nested)


def _manifest_summary(manifest):
    if not isinstance(manifest, dict):
        return None
    tasks = [t.get("id") for t in manifest.get("tasks") or [] if isinstance(t, dict)]
    return {"arms": list(manifest.get("arms") or []), "tasks": tasks,
            "model": manifest.get("model"), "reasoning_effort": manifest.get("reasoning_effort"),
            "sessions_per_arm": manifest.get("sessions_per_arm"), "suite": manifest.get("suite")}


def _flag(flags, name, detail, arm=None, task=None):
    entry = {"flag": name, "detail": detail}
    if arm is not None:
        entry["arm"] = arm
    if task is not None:
        entry["task"] = task
    flags.append(entry)


def _arm_totals(cells):
    out = {"cells": len(cells)}
    for k in TOKEN_FIELDS + COUNT_FIELDS:
        out[k] = sum(_int(c.get(k)) for c in cells.values())
    out["largest_command_output"] = max([c.get("largest_command_output", 0)
                                         for c in cells.values()] or [0])
    out["est_cost_usd"] = round(sum(c["est_cost_usd"] for c in cells.values()), 6)
    out["cache_ratio_pct"] = (round(100.0 * out["cached_input"] / out["input"], 2)
                              if out["input"] else None)
    scored = [c["passed"] for c in cells.values() if c.get("passed") is not None]
    out["passed"] = sum(scored) if scored else None
    out["scored_cells"] = len(scored)
    return out


def pct(new, old):
    return None if not old else round((new / old - 1.0) * 100.0, 2)


def read_batch(batch_dir, bench_root):
    rel = _rel(batch_dir, bench_root)
    entry = {"batch": rel, "path": "benchmark/" + rel, "suite": rel.split("/")[0],
             "on_disk": True, "status": None, "reason": None, "flags": []}
    manifest = _read_json(os.path.join(batch_dir, "manifest.json"))
    entry["manifest"] = _manifest_summary(manifest)
    raw, nested = _cell_dirs(batch_dir)
    entry["nested_runs"] = nested
    for n in nested:
        _flag(entry["flags"], "nested_run", "sub-run %s has its own manifest.json" % n)
    cells = {}
    scope_of = {}
    for arm, task, d, scope in raw:
        cell = read_cell(d, arm, task)
        cells.setdefault(arm, {})[task] = cell
        scope_of[arm] = scope
        for name, detail in cell.pop("flags"):
            _flag(entry["flags"], name, detail, arm, task)
    entry["n_cells"] = sum(len(v) for v in cells.values())
    if not cells:
        names = sorted(os.listdir(batch_dir))
        entry["status"] = "empty"
        if names == ["manifest.json"]:
            entry["reason"] = "manifest.json only; no cell was written (smoke or aborted run)"
        else:
            entry["reason"] = ("no usage.jsonl or result.json in any cell; only %s"
                               % _describe_tree(batch_dir))
        entry["arms"] = {}
        entry["cells"] = {}
        entry["invocations"] = []
        entry["time_span_utc"] = None
        return entry

    # Per-scope integrity checks: the top-level run and each nested run.
    scopes = sorted(set(scope_of.values()))
    entry["invocations"] = []
    for scope in scopes:
        arms = sorted(a for a in cells if scope_of[a] == scope)
        invs = sorted({c["invocation"] or "unknown" for a in arms for c in cells[a].values()})
        entry["invocations"].append({"scope": scope or ".", "ids": invs})
        if len(invs) > 1:
            counts = {}
            for a in arms:
                for c in cells[a].values():
                    key = c["invocation"] or "unknown"
                    counts[key] = counts.get(key, 0) + 1
            _flag(entry["flags"], "mixed_invocation",
                  "%s: %d runner invocations wrote cells (%s)"
                  % (scope or "top-level", len(invs),
                     ", ".join("%d cells" % counts[i] for i in invs)))
        tasks = set()
        for a in arms:
            tasks |= set(cells[a])
        if scope == "" and entry["manifest"]:
            m_tasks = set(t for t in entry["manifest"]["tasks"] if t)
            m_arms = set(entry["manifest"]["arms"])
            d_arms = set(a for a in arms)
            if m_tasks != tasks or (m_arms and m_arms != d_arms):
                _flag(entry["flags"], "manifest_cells_mismatch",
                      "manifest lists %d arm(s) x %d task(s); disk has %d arm(s) x %d task(s)"
                      % (len(m_arms), len(m_tasks), len(d_arms), len(tasks)))
            tasks |= m_tasks
        for a in arms:
            missing = sorted(tasks - set(cells[a]))
            if missing:
                _flag(entry["flags"], "missing_cells",
                      "%d of %d task(s) missing: %s" % (len(missing), len(tasks),
                                                         ", ".join(missing)), a)

    entry["arms"] = {}
    for arm in sorted(cells):
        tot = _arm_totals(cells[arm])
        tot["policy_sha256"] = policy_sha256(cells[arm])
        scope = scope_of[arm]
        normal = (scope + "/" if scope else "") + NORMAL_ARM
        tot["delta_total_pct_vs_normal"] = None
        tot["paired_cells_vs_normal"] = None
        if normal in cells and arm != normal:
            common = sorted(set(cells[arm]) & set(cells[normal]))
            a = sum(cells[arm][t]["total"] for t in common)
            b = sum(cells[normal][t]["total"] for t in common)
            tot["delta_total_pct_vs_normal"] = pct(a, b)
            tot["paired_cells_vs_normal"] = len(common)
        entry["arms"][arm] = tot

    times = [c[k] for v in cells.values() for c in v.values()
             for k in ("result_mtime", "usage_mtime") if k in c]
    entry["time_span_utc"] = [_utc(min(times)), _utc(max(times))] if times else None
    entry["cells"] = {arm: {task: _public_cell(c) for task, c in sorted(v.items())}
                      for arm, v in sorted(cells.items())}
    names = {f["flag"] for f in entry["flags"]}
    incomplete = names & {"missing_cells", "no_turn_completed", "no_result_json"}
    entry["status"] = "incomplete" if incomplete else "complete"
    if incomplete:
        entry["reason"] = ", ".join(sorted(incomplete))
    return entry


def _describe_tree(batch_dir):
    files = 0
    dirs = set()
    for dirpath, _, filenames in os.walk(batch_dir):
        files += len(filenames)
        if filenames:
            dirs.add(_rel(dirpath, batch_dir).split("/")[0])
    return "%d workspace file(s) under %s" % (files, ", ".join(sorted(dirs)) or "nothing")


def _public_cell(c):
    keep = TOKEN_FIELDS + COUNT_FIELDS + ("largest_command_output", "result_total",
                                          "skill_sha256", "invocation")
    out = {k: c.get(k) for k in keep if k in c}
    out["est_cost_usd"] = round(c["est_cost_usd"], 6)
    return out


def build_census(bench_root, previous=None):
    batches = [read_batch(d, bench_root) for d in find_batches(bench_root)]
    seen = {b["batch"] for b in batches}
    for old in (previous or {}).get("batches", []):
        if old.get("batch") in seen:
            continue
        carried = dict(old)
        carried["on_disk"] = False
        carried["status"] = "not_on_disk"
        carried["reason"] = ("listed by an earlier census but not on this disk "
                             "(owner-machine only, gitignored); values carried over unverified")
        batches.append(carried)
    batches.sort(key=lambda b: b["batch"])
    flags = {}
    for b in batches:
        for f in b.get("flags", []):
            flags[f["flag"]] = flags.get(f["flag"], 0) + 1
    return {
        "schema": SCHEMA,
        "generator": "benchmark/recompute.py",
        "about": ("Census of every benchmark/**/runs*/ directory, recomputed from raw "
                  "usage.jsonl (turn.completed usage) without importing tokenme. All "
                  "numbers are exploratory and in-sample; est_cost_usd uses an "
                  "unverified price formula."),
        "definitions": {
            "total": "input + output tokens, summed over turn.completed events",
            "fresh_input": "input - cached_input",
            "policy_sha256": "sha256 of sorted '<case>:<skill_sha256>' lines joined by newline",
            "delta_total_pct_vs_normal": "arm total vs the same batch's '%s' arm over "
                                         "paired cells" % NORMAL_ARM,
            "rewrite_slack_seconds": REWRITE_SLACK_S,
        },
        "n_batches": len(batches),
        "flag_counts": dict(sorted(flags.items())),
        "batches": batches,
    }


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

def _n(v):
    return "-" if v is None else "{:,}".format(v)


def _p(v):
    return "-" if v is None else "%+.2f%%" % v


def render_md(census):
    lines = [
        "# Run history",
        "",
        "Generated by `benchmark/recompute.py --all --out benchmark/history`. Do not edit",
        "by hand. Every batch directory matching `benchmark/**/runs*` is listed, including",
        "smoke runs, aborted runs and variants that were never published. Totals are",
        "recomputed from raw `usage.jsonl` (`turn.completed` usage) by a parser that does",
        "not import tokenme.",
        "",
        "All numbers here are exploratory and in-sample: n=10 cases (n=5 for the provider",
        "pilot), k=1 session per cell, on tickets the policy was tuned on. Single-batch",
        "deltas carry roughly 12-16pp of run-to-run noise (see CLAIMS.md). Estimated cost",
        "uses an unverified price formula and is not a bill. mtime-based flags are only",
        "meaningful on the disk the runner wrote to.",
        "",
        "Batches: %d. Flags: %s." % (census["n_batches"], ", ".join(
            "%s %d" % kv for kv in census["flag_counts"].items()) or "none"),
        "",
        "| Batch | Status | Arms | Cells | Invocations | Time span (UTC) | Flags |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for b in census["batches"]:
        span = b.get("time_span_utc")
        span_s = "%s to %s" % (span[0], span[1][11:]) if span else "-"
        inv = sum(len(i["ids"]) for i in b.get("invocations") or [])
        names = sorted({f["flag"] for f in b.get("flags", [])})
        lines.append("| `%s` | %s | %d | %d | %s | %s | %s |" % (
            b["batch"], b["status"], len(b.get("arms") or {}), b.get("n_cells", 0),
            inv or "-", span_s, ", ".join(names) or "-"))
    lines += ["", "## Normal arm per batch", "",
              "| Batch | Cells | Normal total | Cache ratio |", "|---|---:|---:|---:|"]
    for b in census["batches"]:
        arm = (b.get("arms") or {}).get(NORMAL_ARM)
        if arm:
            lines.append("| `%s` | %d | %s | %s |" % (
                b["batch"], arm["cells"], _n(arm["total"]),
                "-" if arm["cache_ratio_pct"] is None else "%.2f%%" % arm["cache_ratio_pct"]))
    for b in census["batches"]:
        lines += ["", "## `%s`" % b["batch"], ""]
        m = b.get("manifest")
        if m:
            lines.append("Manifest: model `%s`, effort `%s`, %d arm(s), %d task(s)." % (
                m.get("model"), m.get("reasoning_effort"), len(m["arms"]), len(m["tasks"])))
        if b.get("reason"):
            lines.append("Status `%s`: %s." % (b["status"], b["reason"]))
        if not b.get("arms"):
            continue
        lines += ["", "| Arm | Cells | Total | Input | Output | Delta vs own Normal "
                  "| Pass | Est. cost | Policy sha256 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
        for name, a in b["arms"].items():
            passed = "-" if a["passed"] is None else "%d/%d" % (a["passed"], a["scored_cells"])
            lines.append("| %s | %d | %s | %s | %s | %s | %s | $%.6f | %s |" % (
                name, a["cells"], _n(a["total"]), _n(a["input"]), _n(a["output"]),
                _p(a["delta_total_pct_vs_normal"]), passed, a["est_cost_usd"],
                "`%s`" % a["policy_sha256"][:16] if a["policy_sha256"] else "-"))
        if b.get("flags"):
            lines += ["", "Flags:", ""]
            for f in b["flags"]:
                where = "/".join(x for x in (f.get("arm"), f.get("task")) if x)
                lines.append("- `%s`%s: %s" % (f["flag"], " (%s)" % where if where else "",
                                                f["detail"]))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLAIMS.md check
# --------------------------------------------------------------------------

NUMBER = re.compile(r"(?<![\w.])([+\-−]?)(\d[\d,]*(?:\.\d+)?)")
HEX64 = re.compile(r"\b[0-9a-f]{64}\b")


def bootstrap_mean_ci(values, seed, rounds=10000):
    """Case-resampling bootstrap of the mean, as provider_total/run.py does it."""
    rng = random.Random(seed)
    est = []
    for _ in range(rounds):
        sample = [values[rng.randrange(len(values))] for _ in values]
        est.append(statistics.mean(sample))
    est.sort()
    return est[int(rounds * 0.025)], est[int(rounds * 0.975) - 1]


def _ordered(cells, report_order):
    if not report_order:
        return sorted(cells)
    known = [c for c in CASE_ORDER if c in cells]
    return known + sorted(c for c in cells if c not in CASE_ORDER)


def _paired(batch, treat, base, field="total", report_order=False):
    t, b = batch["cells"][treat], batch["cells"][base]
    return [(c, t[c][field], b[c][field]) for c in _ordered(t, report_order) if c in b]


def _arm_pct(batch, treat, base, field):
    return pct(batch["arms"][treat][field], batch["arms"][base][field])


def _recipe_headline_table(batch):
    a = batch["arms"]
    return [("tokens", a["baseline"]["total"]), ("tokens", a["tokenme_v4"]["total"])]


def _recipe_reasoning(batch):
    a = batch["arms"]
    return [("tokens", a["tokenme_v4"]["reasoning"]), ("tokens", a["baseline"]["reasoning"]),
            ("pct", _arm_pct(batch, "tokenme_v4", "baseline", "reasoning")),
            ("tokens", a["tokenme_v4"]["cached_input"]), ("tokens", a["baseline"]["cached_input"])]


def _recipe_commands(batch):
    a = batch["arms"]
    out = []
    for f in ("commands", "command_output_chars", "largest_command_output"):
        out += [("tokens", a["baseline"][f]), ("tokens", a["tokenme_v4"][f])]
    return out


def _recipe_bootstrap(batch):
    deltas = [float(t - b) for _, t, b in _paired(batch, "tokenme_v4", "baseline")]
    lo17, hi17 = bootstrap_mean_ci(deltas, 17)
    audit = [float(t - b) for _, t, b in
             _paired(batch, "tokenme_v4", "baseline", report_order=True)]
    lo, hi = bootstrap_mean_ci(audit, 12345)
    return [("approx", statistics.mean(deltas), 0.05),
            ("approx", lo17, 0.05), ("approx", hi17, 0.05),
            ("approx", lo, 0.5), ("approx", hi, 0.5)]


def _recipe_per_case(batch):
    rows = _paired(batch, "tokenme_v4", "baseline")
    lower = sum(1 for _, t, b in rows if t < b)
    by = {c: pct(t, b) for c, t, b in rows}
    rtk = [(t, b) for c, t, b in rows if c.startswith("rtk_")]
    stratum = (sum(t for t, _ in rtk) / sum(b for _, b in rtk) - 1) * 100
    return [("tokens", lower)] + [("pct", by[c]) for c in
                                  ("rtk_errors", "pony_dedupe", "rtk_redact", "rtk_routes")] + [
        ("approx", stratum, 0.05)]


def _recipe_v3_vs_v2(batch):
    deltas = [float(t - b) for _, t, b in _paired(batch, "tokenme_v3", "tokenme_v2")]
    lo, hi = bootstrap_mean_ci(deltas, 17)
    return [("pct", _arm_pct(batch, "tokenme_v3", "tokenme_v2", "total")),
            ("pct", pct(batch["arms"]["tokenme_v3"]["est_cost_usd"],
                        batch["arms"]["tokenme_v2"]["est_cost_usd"])),
            ("approx", statistics.mean(deltas), 0.5), ("approx", lo, 0.5), ("approx", hi, 0.5)]


# Claim id -> (batch, recipe). A `reproduced` row without a recipe fails the
# check: adding a reproduced claim means adding the code that recomputes it.
RECIPES = {
    "C01": ("audit_10_case/runs_v4_luna_2", _recipe_headline_table),
    "C03": ("audit_10_case/runs_v4_luna_2", _recipe_reasoning),
    "C07": ("audit_10_case/runs_v4_luna_2", _recipe_commands),
    "C10": ("audit_10_case/runs_v4_luna_2", _recipe_bootstrap),
    "C11": ("audit_10_case/runs_v4_luna_2", _recipe_per_case),
    "C15": ("audit_10_case/runs_latest_six_v3", _recipe_v3_vs_v2),
}


def claims_rows(text):
    rows = []
    for line in text.splitlines():
        if not re.match(r"^\|\s*C\d{2}\s*\|", line):
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) >= 8:
            rows.append(cols)
    return rows


def _numbers(text):
    out = []
    for sign, num in NUMBER.findall(text):
        try:
            value = float(num.replace(",", ""))
        except ValueError:
            continue
        out.append((sign.replace("−", "-") or None, value))
    return out


def _found(kind, value, numbers, tol=0.01):
    if kind == "tokens":
        return any(abs(v - value) < 1e-9 for _, v in numbers)
    tol = 0.01 if kind == "pct" else tol
    for sign, v in numbers:
        signed = -v if sign == "-" else v
        if sign and abs(signed - value) <= tol + 1e-9:
            return True
        if not sign and abs(v - abs(value)) <= tol + 1e-9:
            return True
    return False


def _fmt(kind, value):
    return "{:,}".format(value) if kind == "tokens" else "%.2f" % value


def _compare_evidence(batch, evidence, problems):
    run = (evidence.get("runs") or {}).get(batch["batch"].rsplit("/", 1)[-1])
    if not run:
        return
    names = {"cells": "cells", "total": "total", "input": "input",
             "cached_input": "cached_input", "fresh_input": "fresh_input",
             "output": "output", "reasoning": "reasoning"}
    for arm, fields in (run.get("arms") or {}).items():
        mine = batch["arms"].get(arm)
        if mine is None:
            problems.append("evidence arm %s not in recompute" % arm)
            continue
        for ev_key, my_key in names.items():
            if ev_key in fields and fields[ev_key] != mine[my_key]:
                problems.append("evidence %s.%s %s != recomputed %s"
                                % (arm, ev_key, fields[ev_key], mine[my_key]))
        if "est_cost_usd" in fields and abs(fields["est_cost_usd"] - mine["est_cost_usd"]) > 1e-6:
            problems.append("evidence %s.est_cost_usd %s != recomputed %s"
                            % (arm, fields["est_cost_usd"], mine["est_cost_usd"]))
        if fields.get("policy_sha256") and fields["policy_sha256"] != mine["policy_sha256"]:
            problems.append("evidence %s.policy_sha256 differs" % arm)
    for arm, value in (run.get("delta_total_pct_vs_baseline") or {}).items():
        mine = (batch["arms"].get(arm) or {}).get("delta_total_pct_vs_normal")
        if mine is None or abs(mine - value) > 0.01 + 1e-9:
            problems.append("evidence delta %s %s != recomputed %s" % (arm, value, mine))


def _strip_for_compare(batch):
    return {"arms": {a: {k: v for k, v in t.items()} for a, t in batch.get("arms", {}).items()},
            "cells": batch.get("cells")}


def check_claims(claims_path, bench_root, census_path, evidence_path, out=sys.stdout):
    with open(claims_path, encoding="utf-8") as fh:
        rows = claims_rows(fh.read())
    census = _read_json(census_path) if census_path and os.path.isfile(census_path) else None
    evidence = _read_json(evidence_path) if evidence_path and os.path.isfile(evidence_path) else {}
    by_batch = {b["batch"]: b for b in (census or {}).get("batches", [])}
    cache = {}
    failures = 0
    checked = 0
    for cols in rows:
        cid, verdict, source, policy = cols[0], cols[3], cols[6], cols[7]
        if "**reproduced**" not in verdict:
            continue
        m = re.search(r"`([^`]+)`", source)
        src = m.group(1) if m else ""
        if not src.startswith("benchmark/"):
            out.write("SKIP %s: source `%s` is not a benchmark run\n" % (cid, src))
            continue
        rel = src[len("benchmark/"):].rstrip("/")
        problems = []
        recipe = RECIPES.get(cid)
        if recipe is None:
            problems.append("no recompute recipe for this reproduced row")
        elif recipe[0] != rel:
            problems.append("row source %s but recipe reads %s" % (rel, recipe[0]))
        batch_dir = os.path.join(bench_root, *rel.split("/"))
        origin = "raw"
        if rel not in cache:
            if os.path.isdir(batch_dir):
                fresh = read_batch(batch_dir, bench_root)
                stale = rel in by_batch and by_batch[rel].get("on_disk", True) and (
                    _strip_for_compare(by_batch[rel]) != _strip_for_compare(fresh))
                cache[rel] = (fresh, "raw", stale)
            elif rel in by_batch and by_batch[rel].get("arms"):
                cache[rel] = (by_batch[rel], "census", False)
            else:
                cache[rel] = (None, None, False)
        batch, origin, stale = cache[rel]
        if batch is None:
            problems.append("raw run not on disk and not in the census")
        else:
            if stale:
                problems.append("committed census is stale for this batch; "
                                "rerun --all --out benchmark/history")
            text = " ".join((cols[1], cols[4], cols[5]))
            numbers = _numbers(text)
            if recipe is not None and recipe[0] == rel:
                try:
                    expected = recipe[1](batch)
                except (KeyError, ZeroDivisionError, statistics.StatisticsError) as exc:
                    expected = []
                    problems.append("recipe failed: %r" % (exc,))
                for item in expected:
                    kind, value = item[0], item[1]
                    tol = item[2] if len(item) > 2 else 0.01
                    if value is None or not _found(kind, value, numbers, tol):
                        problems.append("recomputed %s %s not in the row"
                                        % (kind, "None" if value is None else _fmt(kind, value)))
            policies = {a["policy_sha256"] for a in batch["arms"].values() if a.get("policy_sha256")}
            for sha in HEX64.findall(policy):
                if sha not in policies:
                    problems.append("policy sha256 %s... matches no arm" % sha[:12])
            _compare_evidence(batch, evidence or {}, problems)
        checked += 1
        if problems:
            failures += 1
            out.write("FAIL %s (%s): %s\n" % (cid, rel, "; ".join(problems)))
        else:
            out.write("OK   %s (%s, from %s)\n" % (cid, rel, origin))
    out.write("%d reproduced row(s) checked, %d failed\n" % (checked, failures))
    return 1 if failures else 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="independent recompute of benchmark runs")
    ap.add_argument("--root", default=HERE, help="benchmark root (default: this directory)")
    ap.add_argument("--all", action="store_true", help="census every runs* directory")
    ap.add_argument("--out", help="write RUN_HISTORY.json and RUN_HISTORY.md here")
    ap.add_argument("--check", metavar="CLAIMS_MD", help="verify the 'reproduced' rows")
    ap.add_argument("--census", help="committed census for --check and carry-over "
                                     "(default: <root>/history/RUN_HISTORY.json)")
    ap.add_argument("--evidence", help="evidence JSON for --check "
                                       "(default: <root>/evidence/claims_audit.json)")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        ap.error("benchmark root %s does not exist" % root)
    if not (args.all or args.check):
        ap.error("give --all and/or --check")
    census_path = args.census or os.path.join(root, "history", "RUN_HISTORY.json")
    rc = 0
    if args.all:
        previous = _read_json(os.path.join(args.out, "RUN_HISTORY.json")) if args.out else None
        census = build_census(root, previous)
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            with open(os.path.join(args.out, "RUN_HISTORY.json"), "w", encoding="utf-8",
                      newline="\n") as fh:
                json.dump(census, fh, indent=1, sort_keys=False)
                fh.write("\n")
            with open(os.path.join(args.out, "RUN_HISTORY.md"), "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write(render_md(census))
            census_path = args.census or os.path.join(args.out, "RUN_HISTORY.json")
        missing = [b["batch"] for b in census["batches"] if not b["on_disk"]]
        sys.stdout.write("%d batch(es), %d not on disk%s\n" % (
            census["n_batches"], len(missing), (": " + ", ".join(missing)) if missing else ""))
    if args.check:
        evidence = args.evidence or os.path.join(root, "evidence", "claims_audit.json")
        rc = check_claims(args.check, root, census_path, evidence)
    return rc


if __name__ == "__main__":
    sys.exit(main())
