"""Shared fixtures for the compressor tests (P3-2, P3-3).

All fixtures are synthetic and were written for the clean-room prototype's
tests (bench/_cleanroom/proto/test_tokenme_compress.py); they are copied
here unchanged.
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
TESTS = ROOT / "tests"
for _p in (str(ROOT), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _support import regression, run_cli, sandbox_env  # noqa: E402,F401


def pytest_v_output(n=60, fails=(10, 40), header=True):
    L = []
    if header:
        L += ["============================= test session starts ==============================",
              "platform linux -- Python 3.12.1, pytest-8.0.0, pluggy-1.4.0 -- /usr/bin/python3",
              "cachedir: .pytest_cache", "rootdir: /work/app", "configfile: pyproject.toml",
              "plugins: cov-4.1.0, asyncio-0.23.3", "collecting ... collected %d items" % n, ""]
    for i in range(n):
        st = "FAILED" if i in fails else "PASSED"
        L.append("tests/test_mod.py::test_case_%03d %s %s[%3d%%]" % (i, st, " " * 20, (i + 1) * 100 // n))
    L += ["", "=================================== FAILURES ==================================="]
    for f in fails:
        L += ["_________________________________ test_case_%03d _________________________________" % f, "",
              "    def test_case_%03d():" % f, ">       assert compute(%d) == %d" % (f, f + 1),
              "E       assert %d == %d" % (f, f + 1), "E        +  where %d = compute(%d)" % (f, f), "",
              "tests/test_mod.py:%d: AssertionError" % (100 + f)]
    L.append("=========================== short test summary info ============================")
    for f in fails:
        L.append("FAILED tests/test_mod.py::test_case_%03d - assert %d == %d" % (f, f, f + 1))
    L.append("========================= %d failed, %d passed in 1.23s =========================" % (
        len(fails), n - len(fails)))
    return "\n".join(L) + "\n"


def cargo_output(n=80, fails=(7, 50)):
    L = ["   Compiling dep%d v0.%d.0" % (i, i) for i in range(15)]
    L += ["    Finished `test` profile [unoptimized + debuginfo] target(s) in 3.20s",
          "     Running unittests src/lib.rs (target/debug/deps/app-0123abcd4567ef89)", "",
          "running %d tests" % n]
    for i in range(n):
        L.append("test mod_%d::tests::case_%d ... %s" % (i % 5, i, "FAILED" if i in fails else "ok"))
    L += ["", "failures:", ""]
    for f in fails:
        L += ["---- mod_%d::tests::case_%d stdout ----" % (f % 5, f),
              "thread 'mod_%d::tests::case_%d' panicked at src/mod_%d.rs:%d:5:" % (f % 5, f, f % 5, 10 + f),
              "assertion `left == right` failed", "  left: 1", " right: 2", ""]
    L += ["", "failures:"] + ["    mod_%d::tests::case_%d" % (f % 5, f) for f in fails]
    L += ["", "test result: FAILED. %d passed; %d failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.50s"
          % (n - len(fails), len(fails)), "", "error: test failed, to rerun pass `--lib`"]
    return "\n".join(L) + "\n"


def git_log_output(n=12):
    L = []
    for i in range(n):
        h = hashlib.sha1(str(i).encode()).hexdigest()
        L += ["commit " + h, "Author: Dev %d <dev%d@example.com>" % (i, i),
              "Date:   Mon Nov %d 10:00:00 2026 +0000" % (i + 1), "", "    feat: change number %d" % i, "    ",
              "    Body paragraph line one for change %d explaining the motivation in some detail." % i,
              "    Body paragraph line two with even more words about the rationale and the tests.",
              "    Another line so that the body is clearly worth eliding in this synthetic log.", "    ",
              "    Co-Authored-By: Someone Else <someone@example.com>"]
        if i == 3:
            L += ["    Reverts 0123abcd4567 which broke src/app.py:42 on main."]
        L.append("")
    return "\n".join(L[:-1]) + "\n"


def diff_output(between=40, crlf=False):
    nl = "\r" if crlf else ""
    ctx = [" ctx line %d%s" % (i, nl) for i in range(between)]
    body = [" head 1" + nl, " head 2" + nl, " head 3" + nl, "-old one" + nl, "+new one" + nl] + ctx + \
           ["-old two" + nl, "+new two" + nl, " tail 1" + nl, " tail 2" + nl, " tail 3" + nl]
    old = sum(1 for l in body if l[0] in " -")
    new = sum(1 for l in body if l[0] in " +")
    L = ["diff --git a/src/app.py b/src/app.py", "index 1111111..2222222 100644", "--- a/src/app.py",
         "+++ b/src/app.py", "@@ -10,%d +10,%d @@ def main():" % (old, new)] + body
    return "\n".join(L) + "\n"


def grep_output():
    L = []
    for i in range(50):
        L.append("src/alpha.py:%d:    value = thing.unwrap_or(%d)" % (10 + i, i))
    for i in range(3):
        L.append("src/beta.py:%d:    other.unwrap_or(%d)" % (5 + i, i))
    for i in range(12):
        L.append("tests/gamma_test.py:%d:    assert x.unwrap_or(%d)" % (100 + i, i))
    return "\n".join(L) + "\n"


def log_output(n=600, error_at=300):
    L = []
    for i in range(n):
        ts = "2026-11-01T08:%02d:%02d.%03dZ" % (i // 60 % 60, i % 60, i % 1000)
        if i == error_at:
            L.append("%s ERROR req=%d db timeout order_id=ord-%d" % (ts, i, 4800 + i))
            L += ["Traceback (most recent call last):", '  File "/srv/app/db.py", line 12, in query',
                  "    raise Timeout()", "app.db.Timeout: statement timeout"]
            continue
        if i == error_at + 100:
            L.append("%s WARN req=%d slow upstream latency_ms=%d" % (ts, i, 4100))
            continue
        L.append("%s INFO req=%d route=/api/v1/orders status=200 latency_ms=%d" % (ts, i, 10 + i % 80))
    return "\n".join(L) + "\n"


def users_json(n=30):
    # written by hand so number literals like 1.10 survive (json.dumps would print 1.1)
    rows = ['  {\n    "id": %d,\n    "name": "user%d",\n    "email": "user%d@example.com",\n'
            '    "active": %s,\n    "score": %d.10\n  }' % (1000 + i, i, i, "true" if i % 2 == 0 else "false", i)
            for i in range(n)]
    return "[\n" + ",\n".join(rows) + "\n]\n"


class HomeMixin:
    """A private TOKENME_HOME per test; every kind enabled (the prototype's
    tests cover log and generic, which are opt-in at runtime)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self._env = os.environ.get("TOKENME_HOME")
        os.environ["TOKENME_HOME"] = self.home

    def tearDown(self):
        if self._env is None:
            os.environ.pop("TOKENME_HOME", None)
        else:
            os.environ["TOKENME_HOME"] = self._env
        self._tmp.cleanup()

    def run_c(self, raw, command, exit_code=None, **kw):
        from tokenme import compress as tc
        kw.setdefault("kinds", ["all"])
        return tc.compress(raw, command, exit_code, home=self.home, **kw)

    def stored(self):
        d = pathlib.Path(self.home) / "recall"
        return sorted(p.name for p in d.rglob("*.bin")) if d.exists() else []
