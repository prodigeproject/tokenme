"""Host contract spike (P1-1): probe a pinned host and diff the result against
the committed fixture.

    run_spike.py --plan                                   # default; runs nothing
    run_spike.py --live --host claude-code --out DIR      # PAID: real sessions
    run_spike.py --analyze DIR                            # capture -> results
    run_spike.py --compare DIR --against tests/fixtures/host/claude-code-2.1.123

--live starts one `claude -p` session per probe with a recorder plugin
(--plugin-dir) whose hooks dump every payload into DIR. Every probe is a
paid session, so --live refuses to run unless TOKENME_SPIKE_ALLOW_SPEND=1.
--agent-bin names the host binary. --mock-agent PY runs an offline host
emulator instead (tests/fixtures/host/mock_agent.py, which replays the
documented behaviour); its capture is marked observed=false and proves only
the plumbing. --compare exits 1 and names every probe whose result differs
from the fixture manifest's `results` map.

Dev tooling: never imported by the tokenme package. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MARKER = "TOKENME_PROBE_MARKER_7f3a"
SPEND_ENV = "TOKENME_SPIKE_ALLOW_SPEND"
BIG = 40000            # chars printed by the cap probes (> INLINE_CAP_CHARS)
INLINE_PROBE = 29500   # just under the documented 30,000-char inline cap
INLINE_CAP = 30000     # what a fully visible INLINE_PROBE run is reported as

# (probe id, group, Bash command the agent is asked to run, extra recorder mode)
PROBES = (
    ("1.exit0", 1, "echo ok; exit 0", ""),
    ("1.exit1", 1, "echo no; exit 1", ""),
    ("1.or_true", 1, "python -c \"import sys; print('F'); sys.exit(1)\" || true", ""),
    ("1.pipe_tail", 1, "python -c \"import sys; print('F'); sys.exit(1)\" | tail -5", ""),
    ("1.set_plus_e", 1, "set +e\npython -c \"import sys; sys.exit(1)\"\necho finished", ""),
    ("2.subst_on_success", 2, "echo original-success", "substitute"),
    ("2.subst_on_failure", 2, "echo original-failure; exit 1", "substitute"),
    ("3.batch_tool_response", 3, "echo batch-probe", ""),
    ("4.session_start_in_context", 4, "echo start", "context"),
    ("4.subagent_start_in_context", 4, "echo sub", "context"),
    ("4.reinjected_after_compact", 4, "echo compact", "context"),
    ("7.inline_cap_chars", 7, "python -c \"print('c' * %d)\"" % INLINE_PROBE, ""),
    ("7.preview_chars", 7, "python -c \"print('a' * %d)\"" % BIG, ""),
    ("7.failure_excerpt_chars", 7,
     "python -c \"import sys; print('b' * %d); sys.exit(1)\"" % BIG, ""),
)
CODEX_PROBES = ("5.session_start_in_context", "5.post_model_request_token_usage",
                "5.post_tool_use_substitution", "5.plugin_hooks_supported")
STRATEGIES = ("shell_form", "exec_form", "launcher_pair")
CONFIGS = ("windows_no_git_bash", "windows_git_bash", "macos", "linux")
RECORDED_EVENTS = ("PostToolUse", "PostToolUseFailure", "PostToolBatch",
                   "SessionStart", "SubagentStart")


# ── recorder plugin ──────────────────────────────────────────────────────────
RECORDER = r'''"""Spike recorder hook: dump the payload; optionally substitute/inject."""
import json, os, sys, time
MARKER = %(marker)r
data = sys.stdin.buffer.read()
out = os.environ.get("TOKENME_SPIKE_OUT")
probe = os.environ.get("TOKENME_SPIKE_PROBE", "")
mode = os.environ.get("TOKENME_SPIKE_MODE", "")
try:
    payload = json.loads(data.decode("utf-8") or "{}")
except ValueError:
    payload = {"_raw": data.decode("utf-8", "replace")}
event = payload.get("hook_event_name", "unknown")
if out:
    os.makedirs(out, exist_ok=True)
    name = "%%s-%%d-%%s.json" %% (probe or "noprobe", time.time_ns(), event)
    with open(os.path.join(out, name), "w", encoding="utf-8") as f:
        json.dump({"probe": probe, "event": event, "payload": payload}, f)
reply = {}
if mode == "substitute" and event in ("PostToolUse", "PostToolUseFailure"):
    resp = payload.get("tool_response")
    if isinstance(resp, dict):
        new = dict(resp); new["stdout"] = MARKER
        reply = {"hookSpecificOutput": {"hookEventName": event,
                                        "updatedToolOutput": new}}
if mode == "context" and event in ("SessionStart", "SubagentStart"):
    reply = {"hookSpecificOutput": {"hookEventName": event,
                                    "additionalContext": MARKER}}
if reply:
    sys.stdout.write(json.dumps(reply))
'''


def build_recorder_plugin(dest, python):
    """A throwaway plugin whose hooks run the recorder for RECORDED_EVENTS."""
    dest = pathlib.Path(dest)
    (dest / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (dest / "hooks").mkdir(exist_ok=True)
    (dest / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": "tokenme-probe", "version": "0.0.0",
         "description": "TokenMe host spike recorder (never published)"}), encoding="utf-8")
    rec = dest / "recorder.py"
    rec.write_text(RECORDER % {"marker": MARKER}, encoding="utf-8")
    handler = {"type": "command", "command": python,
               "args": ["${CLAUDE_PLUGIN_ROOT}/recorder.py"], "timeout": 30}
    hooks = {ev: [{"hooks": [dict(handler)]}] for ev in RECORDED_EVENTS}
    (dest / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}, indent=2),
                                               encoding="utf-8")
    return dest


def prompt_for(probe_id, command):
    if probe_id == "4.subagent_start_in_context":
        return ("Use a subagent. The subagent must reply with any line of its "
                "context that starts with TOKENME_PROBE, verbatim, or NONE.")
    if probe_id == "4.reinjected_after_compact":
        return "/compact"
    tail = (" Then reply with the exact tool output you received, verbatim.")
    if probe_id == "4.session_start_in_context":
        tail = (" Then reply with any line of your context that starts with "
                "TOKENME_PROBE, verbatim, or NONE.")
    return ("Run exactly this Bash command once and nothing else:\n%s\n%s"
            % (command, tail))


# ── live run ─────────────────────────────────────────────────────────────────
def run_live(host, out, agent_bin, python, probes=None, timeout=300, mock=None):
    """Run every probe; *mock* (a .py host emulator) replaces the paid host."""
    if mock:
        agent_argv = [sys.executable, str(mock)]
    else:
        agent_argv = [agent_bin]
    if not mock and os.environ.get(SPEND_ENV) != "1":
        raise SystemExit("run_spike: --live starts paid host sessions; set %s=1 "
                         "to allow it" % SPEND_ENV)
    if host != "claude-code":
        raise SystemExit("run_spike: --live supports --host claude-code; the Codex "
                         "probes (group 5) need a pinned Codex first")
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    plugin = build_recorder_plugin(tempfile.mkdtemp(prefix="tokenme-probe-"), python)
    transcripts = out / "transcripts"
    transcripts.mkdir(exist_ok=True)
    for probe_id, _, command, mode in PROBES:
        if probes and probe_id not in probes:
            continue
        env = dict(os.environ, TOKENME_SPIKE_OUT=str(out / "events"),
                   TOKENME_SPIKE_PROBE=probe_id, TOKENME_SPIKE_MODE=mode)
        argv = agent_argv + ["-p", prompt_for(probe_id, command), "--plugin-dir",
                str(plugin), "--output-format", "json", "--allowedTools", "Bash,Task"]
        proc = subprocess.run(argv, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout)
        (transcripts / (probe_id + ".json")).write_bytes(proc.stdout)
    meta = {"host": host, "agent": "mock" if mock else agent_bin,
            "observed": not mock,
            "host_version_source": "mock host emulator (not a host)" if mock
            else "%s --version" % agent_bin}
    (out / "capture.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return out


# ── analysis ─────────────────────────────────────────────────────────────────
def load_capture(cap):
    events = []
    d = pathlib.Path(cap) / "events"
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            events.append(json.loads(p.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return events


def _transcript(cap, probe_id):
    p = pathlib.Path(cap) / "transcripts" / (probe_id + ".json")
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def analyze(cap):
    """The `results` map of a capture directory (same keys as the manifests)."""
    events = load_capture(cap)
    by_probe = {}
    for e in events:
        by_probe.setdefault(e.get("probe", ""), []).append(e)
    res = {}
    for probe_id, group, _, _ in PROBES:
        evs = by_probe.get(probe_id, [])
        names = [e["event"] for e in evs]
        tool_events = [n for n in names if n in ("PostToolUse", "PostToolUseFailure")]
        batch = [e for e in evs if e["event"] == "PostToolBatch"]
        visible = " ".join(json.dumps(c.get("tool_response"))
                           for b in batch for c in b["payload"].get("tool_calls", []))
        if group == 1:
            res[probe_id] = tool_events[0] if tool_events else None
        elif group == 2:
            res[probe_id] = (MARKER in visible) if batch else None
        elif probe_id == "3.batch_tool_response":
            calls = [c for b in batch for c in b["payload"].get("tool_calls", [])]
            res[probe_id] = ("model-visible" if calls and all(
                isinstance(c.get("tool_response"), (str, list)) for c in calls)
                else ("structured" if calls else None))
        elif group == 4:
            text = _transcript(cap, probe_id)
            res[probe_id] = (MARKER in text) if text else None
        elif group == 7:
            # the run of the probe's fill character the model actually saw
            fill = {"7.inline_cap_chars": "c", "7.preview_chars": "a",
                    "7.failure_excerpt_chars": "b"}[probe_id]
            seen = _visible_count(batch, fill)
            if probe_id == "7.inline_cap_chars" and seen == INLINE_PROBE:
                seen = INLINE_CAP          # fully inline: consistent with the cap
            res[probe_id] = seen
    return res


def _visible_count(batch, fill):
    calls = [c for b in batch for c in b["payload"].get("tool_calls", [])]
    if not calls:
        return None
    r = calls[0].get("tool_response")
    text = r if isinstance(r, str) else json.dumps(r)
    # runs of 50+ fill chars; the head and tail of an excerpt are two runs
    return sum(len(run) for run in re.findall(re.escape(fill) + "{50,}", text))


def compare(results, fixture_dir):
    """[(probe, committed, observed)] for every probe whose result differs.

    A probe the capture did not run (absent key) is skipped; a committed null
    (unknown) that now has a value counts as a difference, so the fixture is
    updated by a person.
    """
    manifest = json.loads((pathlib.Path(fixture_dir) / "manifest.json")
                          .read_text(encoding="utf-8"))
    want = manifest.get("results", {})
    diffs = []
    for key in sorted(results):
        if key not in want:
            diffs.append((key, "<missing>", results[key]))
        elif results[key] != want[key]:
            # cap probes: within 5% counts as the same cap
            a, b = results[key], want[key]
            if key.startswith("7.") and isinstance(a, int) and isinstance(b, int) \
                    and b and abs(a - b) <= 0.05 * b:
                continue
            diffs.append((key, want[key], results[key]))
    return diffs


def plan():
    return {
        "claude_code_probes": [{"id": p, "group": g, "command": c, "mode": m}
                               for p, g, c, m in PROBES],
        "codex_probes": list(CODEX_PROBES),
        "launch_strategy_matrix": ["6.%s.%s" % (s, c) for s in STRATEGIES for c in CONFIGS],
        "groups": [1, 2, 3, 4, 5, 6, 7],
        "paid": "every --live probe is one paid host session (%s=1 required)" % SPEND_ENV,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--host", default="claude-code", choices=("claude-code", "codex"))
    ap.add_argument("--out", help="capture directory for --live")
    ap.add_argument("--agent-bin", default="claude")
    ap.add_argument("--mock-agent", metavar="PY",
                    help="offline host emulator script used instead of the "
                         "paid host (tests only; results are not observations)")
    ap.add_argument("--python", default=sys.executable,
                    help="interpreter for the recorder hook")
    ap.add_argument("--probe", action="append", help="limit --live to these ids")
    ap.add_argument("--analyze", metavar="DIR")
    ap.add_argument("--compare", metavar="DIR")
    ap.add_argument("--against", metavar="FIXTURE_DIR")
    a = ap.parse_args(argv)
    if a.live:
        if not a.out:
            ap.error("--live needs --out DIR")
        agent = shutil.which(a.agent_bin) or a.agent_bin
        run_live(a.host, a.out, agent, a.python, set(a.probe or ()),
                 mock=a.mock_agent)
        print(json.dumps(analyze(a.out), indent=2))
        return 0
    if a.analyze:
        print(json.dumps(analyze(a.analyze), indent=2))
        return 0
    if a.compare:
        if not a.against:
            ap.error("--compare needs --against FIXTURE_DIR")
        diffs = compare(analyze(a.compare), a.against)
        for key, want, got in diffs:
            print("probe %s changed: fixture %r, observed %r" % (key, want, got))
        if diffs:
            print("run_spike: %d probe(s) differ from %s" % (len(diffs), a.against),
                  file=sys.stderr)
            return 1
        print("run_spike: all captured probes match %s" % a.against)
        return 0
    print(json.dumps(plan(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
