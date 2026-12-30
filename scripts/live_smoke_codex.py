"""Live smoke for Codex (P1-2): `codex exec` with `print-hooks --host codex`
hooks records an event.

    live_smoke_codex.py [--json OUT]                       # PAID: one session
    live_smoke_codex.py --dry-run                          # print the plan only

TokenMe ships no .codex-plugin manifest yet (the plugin-root variable for
Codex plugin hooks is undocumented; docs/host-conformance.md, group 5), so
this smoke wires hooks the supported way: `tokenme print-hooks --host codex`
written to a hooks.json under a temporary CODEX_HOME. The user's ~/.codex is
never touched. It refuses to run without TOKENME_SMOKE_ALLOW_SPEND=1. The
Codex session id is read from the first JSONL event that carries one
(`thread_id` or `session_id`): an unverified assumption until a pinned Codex
has been probed. Exit 0 pass, 1 no event, 2 setup error. Dev tooling.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tokenme import cli, tracker  # noqa: E402

SPEND_ENV = "TOKENME_SMOKE_ALLOW_SPEND"
PROMPT = "Run exactly this shell command once: echo tokenme-smoke"


def plan(codex_home, tokenme_home):
    shell = "powershell" if os.name == "nt" else "bash"
    cfg = cli.hook_config("codex", shell, cli.check_interpreter(sys.executable))
    return {"codex_home": codex_home, "tokenme_home": tokenme_home,
            "hooks_json": cfg,
            "argv": ["codex", "exec", "--json", "--skip-git-repo-check", PROMPT]}


def _session_id(stdout):
    for line in stdout.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            for k in ("thread_id", "session_id"):
                if isinstance(ev.get(k), str):
                    return ev[k]
    return None


def run(dry_run=False, timeout=300):
    codex_home = tempfile.mkdtemp(prefix="tokenme-codex-home-")
    tokenme_home = tempfile.mkdtemp(prefix="tokenme-smoke-")
    p = plan(codex_home, tokenme_home)
    if dry_run:
        return dict(p, dry_run=True, passed=None)
    if os.environ.get(SPEND_ENV) != "1":
        raise SystemExit("live_smoke_codex: a live run is a paid session; set %s=1"
                         % SPEND_ENV)
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("live_smoke_codex: codex is not installed")
    pathlib.Path(codex_home, "hooks.json").write_text(json.dumps(p["hooks_json"]),
                                                      encoding="utf-8")
    env = dict(os.environ, CODEX_HOME=codex_home, TOKENME_HOME=tokenme_home)
    proc = subprocess.run([codex] + p["argv"][1:], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout)
    sid = _session_id(proc.stdout)
    os.environ["TOKENME_HOME"] = tokenme_home
    events = len(tracker.load_session(tracker.safe_session_id(sid))) if sid else 0
    return {"host": "codex", "agent_rc": proc.returncode, "session_id": sid,
            "events": events, "passed": bool(sid) and events >= 1}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", metavar="OUT")
    a = ap.parse_args(argv)
    res = run(a.dry_run)
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))
    return 0 if res["passed"] in (True, None) else 1


if __name__ == "__main__":
    sys.exit(main())
