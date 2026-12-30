"""Helpers for the bench/ tests (P2-1, P2-5).

bench/ is dev tooling (not the runtime package); its modules import each
other as top-level names, so the tests put bench/ on sys.path. Everything a
test writes lives in a temp dir, and in-process runs patch HOME, TOKENME_HOME
and friends to a sandbox (tests/_support.sandbox_env).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench"
if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _support import sandbox_env  # noqa: E402

GIT = shutil.which("git")

# bench/ is Python 3.10+ dev tooling, but the unit job runs these tests on
# every supported runtime version. A test that needs more says so here.
needs_py310 = unittest.skipUnless(sys.version_info >= (3, 10),
                                  "bench tooling needs Python 3.10+")
needs_toml = unittest.skipUnless(sys.version_info >= (3, 11),
                                 "tomllib (Python 3.11+) needed to read arm files")
BENCH_FILES = ("analyze.py", "stats.py", "power.py", "report.py", "runner.py", "ledger.py",
               "prereg.py", "prereg.schema.json", "hosts/__init__.py",
               "hosts/claude_code.py", "hosts/codex.py", "hosts/mock.py")


def sandboxed(tmp):
    """Patch os.environ so HOME-like variables and git config live under *tmp*."""
    env = sandbox_env(pathlib.Path(tmp) / "env",
                      {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_TERMINAL_PROMPT": "0"})
    return mock.patch.dict(os.environ, env, clear=True)


def call(main, argv):
    """(exit code, stdout, stderr) of an in-process main(argv)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = main(argv)
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


def write_json(path, obj):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    return path


def pack(n_tasks, strata=("code", "prose", "tool")):
    return {"suite": "test", "tasks": [
        {"id": "t%02d" % i, "ticket": "ticket %d" % i, "stratum": strata[i % len(strata)],
         "files": {"README.md": "task %d\n" % i}} for i in range(n_tasks)]}


ARMS4 = [{"id": "normal", "family": "control"},
         {"id": "normal_b", "family": "aa"},
         {"id": "tm_c2", "family": "decision", "injection": {"kind": "policy", "id": "C2"},
          "neutral": "tm_n2"},
         {"id": "tm_n2", "family": "neutral", "injection": {"kind": "policy", "id": "N2"}}]


def design(pack_path, host="claude-code", arms=None, k=1, seed=7, workers=2, run_id=None,
           mode="exploratory"):
    d = {"mode": mode, "host": {"name": host, "model": "tokenme-mock-1", "effort": "low",
                                "cli_version": "mock", "binary_sha256": "mock"},
         "pack": str(pack_path).replace(os.sep, "/"), "arms": arms or ARMS4,
         "design": {"k": k, "seed": seed, "workers": workers, "bootstrap_B": 1000}}
    if run_id:
        d["run_id"] = run_id
    return d


def git(repo, *args):
    return subprocess.run([GIT, "-C", str(repo), "-c", "user.name=bench-test",
                           "-c", "user.email=bench-test@example.invalid",
                           "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false"]
                          + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=60, check=True)


def make_repo(tmp, charter=True):
    """A temp git repo with bench/ code, a charter, a pack and a committed prereg.

    Returns (repo, prereg_path). Call inside sandboxed(tmp).
    """
    import prereg
    repo = pathlib.Path(tmp) / "repo"
    (repo / "bench" / "hosts").mkdir(parents=True)
    for rel in BENCH_FILES:
        shutil.copyfile(BENCH / rel, repo / "bench" / rel)
    # the plugin bundle too: a confirmatory run checks that the runner's own
    # checkout (this one) matches the prereg, not only --repo (P2-1 review)
    for rel in prereg.plugin_files(str(ROOT)):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, repo / rel)
    if charter:
        doc = json.loads((BENCH / "charter.json").read_text(encoding="utf-8"))
        write_json(repo / "bench" / "charter.json", doc)
    write_json(repo / "packs" / "dev.json", pack(3))
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "bench tree")
    d = design("packs/dev.json", run_id="cc-confirm-test", mode="confirmatory")
    doc = prereg.build(d, str(repo))
    out = repo / "prereg" / "cc-confirm-test"
    prereg.write(doc, str(out))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "prereg")
    return repo, out / "prereg.json"
