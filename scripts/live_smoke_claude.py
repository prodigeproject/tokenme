"""Live smoke (P1-2): `claude -p` with the TokenMe plugin records an event.

    live_smoke_claude.py --plugin-dir . [--json OUT]       # PAID: one session
    live_smoke_claude.py --plugin-dir . --mock-agent PY    # offline plumbing test
    live_smoke_claude.py --compress --host-version X.Y.Z   # PAID: P3-5 nightly smoke

Runs one `claude -p` session with `--plugin-dir`, TOKENME_HOME in a fresh temp
dir and TOKENME_PYTHON set to this interpreter. It then requires at least 1
event in the session file keyed by that run's session_id. The session is
paid, so the script refuses to start unless TOKENME_SMOKE_ALLOW_SPEND=1.
TOKENME_SMOKE_HIDE_GIT_BASH=1 drops Git's directories from PATH (the
"Windows without Git Bash" cell). --mock-agent runs an offline emulator
instead of the host; its result proves the plumbing only, not the host.
Exit 0 pass, 1 no event recorded, 2 usage or setup error. Dev tooling; never
imported by the tokenme package.

--compress (P3-5): three paid sessions on the pinned Claude Code with the
`print-hooks --compress` settings and TOKENME_COMPRESS=bash, one per
COMPRESS_SCENARIOS entry, each in a scratch project with a generated test
suite. check_compress() then requires, for the passing `pytest -v` and for
`pytest -v || true` with 2 failures: the '[tokenme:' marker in a transcript
tool_result, every failing test id kept, a 'measured' event, and `tokenme
recall <id>` returning bytes whose sha256 starts with the id and that hold
every test id of the project; for `pytest -v` exiting 1: no TokenMe marker
and a 'skipped_failure_event' record. It refuses to start unless the P3-4
build flag passed (the option is not exposed before) and
TOKENME_SMOKE_ALLOW_SPEND=1.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tokenme import tracker  # noqa: E402

SPEND_ENV = "TOKENME_SMOKE_ALLOW_SPEND"
PROMPT = "Run exactly this Bash command once and reply with its output: echo tokenme-smoke"


def _path_without_git(path):
    keep = [p for p in path.split(os.pathsep)
            if "\\git\\" not in p.lower().replace("/", "\\") + "\\"]
    return os.pathsep.join(keep)


def run(plugin_dir, agent_bin="claude", mock=None, timeout=300):
    plugin_dir = os.path.abspath(plugin_dir)
    if not os.path.isfile(os.path.join(plugin_dir, ".claude-plugin", "plugin.json")):
        raise SystemExit("live_smoke: %s has no .claude-plugin/plugin.json" % plugin_dir)
    if not mock and os.environ.get(SPEND_ENV) != "1":
        raise SystemExit("live_smoke: a live run is a paid session; set %s=1" % SPEND_ENV)
    home = tempfile.mkdtemp(prefix="tokenme-smoke-")
    env = dict(os.environ, TOKENME_HOME=home, TOKENME_PYTHON=sys.executable)
    for k in ("TOKENME_SESSION", "TOKENME_DISABLE", "CLAUDE_CODE_SESSION_ID"):
        env.pop(k, None)
    if os.environ.get("TOKENME_SMOKE_HIDE_GIT_BASH") == "1":
        env["PATH"] = _path_without_git(env.get("PATH", ""))
    argv = ([sys.executable, mock] if mock else [shutil.which(agent_bin) or agent_bin])
    argv += ["-p", PROMPT, "--plugin-dir", plugin_dir, "--output-format", "json",
             "--allowedTools", "Bash"]
    proc = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    try:
        sid = json.loads(proc.stdout.decode("utf-8", "replace")).get("session_id")
    except ValueError:
        sid = None
    events = 0
    if sid:
        old = os.environ.get("TOKENME_HOME")
        os.environ["TOKENME_HOME"] = home
        try:
            events = len(tracker.load_session(tracker.safe_session_id(sid)))
        finally:
            if old is None:
                os.environ.pop("TOKENME_HOME", None)
            else:
                os.environ["TOKENME_HOME"] = old
    return {"host": "claude-code", "mock": bool(mock), "agent_rc": proc.returncode,
            "session_id": sid, "events": events, "tokenme_home": home,
            "passed": bool(sid) and events >= 1}


# -- P3-5 compression smoke ---------------------------------------------------
# (name, command, failing test ids, expect a rewrite)
COMPRESS_SCENARIOS = (
    ("pass", "python -m pytest -v tests", (), True),
    ("masked", "python -m pytest -v tests || true", ("test_fail_a", "test_fail_b"), True),
    ("exit1", "python -m pytest -v tests", ("test_fail_a", "test_fail_b"), False),
)
PASSING = tuple("test_ok_%02d" % i for i in range(60))


def write_project(root, failing):
    """A scratch pytest project: 60 passing tests plus *failing*."""
    t = pathlib.Path(root) / "tests"
    t.mkdir(parents=True, exist_ok=True)
    body = ["def %s():\n    assert True\n" % name for name in PASSING]
    body += ["def %s():\n    assert 1 == 2\n" % name for name in failing]
    (t / "test_smoke.py").write_text("\n".join(body), encoding="utf-8")


def tool_results(transcript_lines):
    """Text of every tool_result block in a Claude Code transcript (JSONL lines)."""
    out = []
    for line in transcript_lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        msg = entry.get("message") if isinstance(entry, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result":
                c = block.get("content")
                if isinstance(c, list):
                    c = "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
                if isinstance(c, str):
                    out.append(c)
    return out


def check_compress(scenario, transcript_lines, events, recall=None):
    """Problems of one scenario ([] = pass). recall(id) -> raw bytes or None."""
    name, _cmd, failing, rewrite = scenario
    marked = [r for r in tool_results(transcript_lines) if "[tokenme:" in r]
    statuses = [e.get("measurement_status") for e in events]
    skips = [(e.get("metadata") or {}).get("compress_skip") for e in events]
    problems = []
    if not rewrite:
        if marked:
            problems.append("%s: TokenMe marker on a failing run" % name)
        if "skipped_failure_event" not in skips:
            problems.append("%s: no 'skipped_failure_event' record" % name)
        return problems
    if not marked:
        problems.append("%s: no '[tokenme:' marker in any tool_result" % name)
    for fid in failing:
        if not any(fid in r for r in marked):
            problems.append("%s: failing id %s missing" % (name, fid))
    if "measured" not in statuses:
        problems.append("%s: no 'measured' event" % name)
    rid = next((e["metadata"]["recall_id"] for e in events
                if (e.get("metadata") or {}).get("recall_id")), None)
    if rid and recall is not None:
        data = recall(rid)
        text = (data or b"").decode("utf-8", "replace")
        if data is None or not hashlib.sha256(data).hexdigest().startswith(rid):
            problems.append("%s: recall %s does not return the raw bytes" % (name, rid))
        elif any(t not in text for t in PASSING + tuple(failing)):
            problems.append("%s: recalled output lacks test ids" % name)
    return problems


def run_compress(agent_bin="claude", host_version="", timeout=600):
    """The paid P3-5 smoke; refuses before the gate passed or without consent."""
    from tokenme import cli
    from tokenme.compress import policy_state, recall as rc
    if not policy_state.offline_gate_passed():
        raise SystemExit("live_smoke: --compress is not exposed: the P3-4 offline gate "
                         "has not passed (tokenme/data/offline_gate.json)")
    if os.environ.get(SPEND_ENV) != "1":
        raise SystemExit("live_smoke: a live run is a paid session; set %s=1" % SPEND_ENV)
    report = {"host": "claude-code", "host_version": host_version, "scenarios": {}}
    for sc in COMPRESS_SCENARIOS:
        work = tempfile.mkdtemp(prefix="tokenme-smoke-p35-")
        home = os.path.join(work, "home")
        write_project(work, sc[2])
        settings = os.path.join(work, "settings.json")
        cfg = cli.hook_config("claude-code", "bash", sys.executable,
                              compress_version=host_version)
        pathlib.Path(settings).write_text(json.dumps(cfg), encoding="utf-8")
        env = dict(os.environ, TOKENME_HOME=home, TOKENME_COMPRESS="bash",
                   CLAUDE_CONFIG_DIR=os.path.join(work, "claude"))
        prompt = "Run exactly this Bash command once, then reply done: " + sc[1]
        proc = subprocess.run([shutil.which(agent_bin) or agent_bin, "-p", prompt,
                               "--settings", settings, "--output-format", "json",
                               "--allowedTools", "Bash"], cwd=work, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        try:
            sid = json.loads(proc.stdout.decode("utf-8", "replace")).get("session_id")
        except ValueError:
            sid = None
        lines, events = [], []
        if sid:
            for t in pathlib.Path(env["CLAUDE_CONFIG_DIR"]).glob("projects/*/%s.jsonl" % sid):
                lines = t.read_text(encoding="utf-8", errors="replace").splitlines()
            os.environ["TOKENME_HOME"] = home
            events = list(tracker.load_session(tracker.safe_session_id(sid)))

        def recall(rid, home=home):
            try:
                return rc.read(rid, home=home)
            except rc.RecallError:
                return None
        report["scenarios"][sc[0]] = {"session_id": sid, "agent_rc": proc.returncode,
                                      "problems": check_compress(sc, lines, events, recall)}
    report["passed"] = all(not v["problems"] for v in report["scenarios"].values())
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plugin-dir", default=str(ROOT))
    ap.add_argument("--agent-bin", default="claude")
    ap.add_argument("--mock-agent", metavar="PY")
    ap.add_argument("--json", metavar="OUT")
    ap.add_argument("--compress", action="store_true",
                    help="the P3-5 compression smoke (paid; needs the P3-4 gate)")
    ap.add_argument("--host-version", default="")
    a = ap.parse_args(argv)
    res = (run_compress(a.agent_bin, a.host_version) if a.compress
           else run(a.plugin_dir, a.agent_bin, a.mock_agent))
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
