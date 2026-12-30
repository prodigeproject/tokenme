"""unittest suite for tokenme_compress (prototype).

Run:  python -m unittest -v test_tokenme_compress      (from this directory)
All fixtures here are synthetic and written for these tests; the optional
dev-corpus idempotence test reads dev_manifest.json if its files exist.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tokenme_compress as tc  # noqa: E402

SCRIPT = str(HERE / "tokenme_compress.py")


# ---------------------------------------------------------------- fixtures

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
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def run_c(self, raw, command, exit_code=None, **kw):
        return tc.compress(raw, command, exit_code, home=self.home, **kw)

    def stored(self):
        d = Path(self.home) / "recall"
        return sorted(p.name for p in d.glob("*.bin")) if d.exists() else []


# ---------------------------------------------------------------- dispatch

class TestDispatch(unittest.TestCase):
    TABLE = [
        # command, kind, masked
        ("git diff src/logger.ts", "git_diff", False),
        ("cd x && cargo test", "cargo_test", False),
        ("pytest -q 2>&1 | tail -50", "pytest", True),
        ("pytest || true", "pytest", True),
        ("pytest; true", "pytest", True),
        ("set +e; pytest", "pytest", True),
        ("set -o pipefail; pytest | tee log.txt", "pytest", False),
        ("pytest && echo done", "pytest", False),
        ("FOO=1 BAR='a b' pytest -x", "pytest", False),
        ("env -u HOME FOO=1 pytest", "pytest", False),
        ("sudo -u build make test", "test_generic", False),
        ("time cargo test --release", "cargo_test", False),
        ("cargo +nightly test -- --nocapture", "cargo_test", False),
        ("cargo test 2>&1 | tail -n 100", "cargo_test", True),
        ("cargo test &", "cargo_test", True),
        ("cargo build", "generic", False),
        ("npx jest --ci", "test_generic", False),
        ("uv run pytest tests/", "pytest", False),
        ("poetry run python -m pytest -k foo", "pytest", False),
        ("python3 -m pytest", "pytest", False),
        ("python -X dev -m pytest", "pytest", False),
        ("C:\\Python313\\python.exe -m pytest", "pytest", False),
        ("git -C repo --no-pager log -5", "git_log", False),
        ("git log --oneline | head -20", "git_log", True),
        ("git status --short", "git_status", False),
        ("git show HEAD", "git_diff", False),
        ("git commit -m 'fix pytest output'", "generic", False),
        ("rg -n foo src", "grep", False),
        ("grep -rn TODO .", "grep", False),
        ("git grep -n foo", "grep", False),
        ("grep pytest notes.txt", "grep", False),
        ("cat app.log", "log", False),
        ("tail -n 200 /var/log/app/server.log", "log", False),
        ("cat pytest.log", "log", False),
        ("cat src/main.py", "file_read", False),
        ("head -50 README.md", "file_read", False),
        ("cat data.json", "json", False),
        ("docker logs -f api", "log", False),
        ("docker compose logs web", "log", False),
        ("kubectl logs pod/x -n ns", "log", False),
        ("kubectl get pods -o json", "json", False),
        ("curl -s https://x/api | jq .", "json", True),
        ("curl -s https://x/api", "json", False),
        ("gh pr list --json number,title", "json", False),
        ("gh pr view 5", "generic", False),
        ("npm test", "test_generic", False),
        ("npm run test:unit", "test_generic", False),
        ("npm install", "generic", False),
        ("go test ./...", "test_generic", False),
        ("./run_tests.sh", "test_generic", False),
        ("./scripts/migrate.sh", "generic", False),
        ("ls -la", "listing", False),
        ("echo pytest", "passthrough", True),
        ("", "passthrough", True),
        ("pytest | grep FAILED", "filter", True),
        ("echo 'a | b' && git status", "git_status", False),
        ("git log --format='%H|%s' -3", "git_log", False),
        ("bash -c \"cd x && pytest -q\"", "pytest", False),
        ("sh -c 'cargo test || true'", "cargo_test", True),
        ("kubectl get pods -A", "listing", False),
        ("docker ps -a", "listing", False),
        ("docker inspect web", "json", False),
        ("pip list", "listing", False),
        ("python -c 'print(1)'", "passthrough", False),
    ]

    def test_dispatch_table(self):
        for cmd, kind, masked in self.TABLE:
            with self.subTest(cmd=cmd):
                ci = tc.parse_command(cmd)
                self.assertEqual(ci.kind, kind)
                self.assertEqual(ci.masked, masked)

    def test_display_pipe_recorded(self):
        ci = tc.parse_command("pytest -q 2>&1 | tail -50")
        self.assertEqual(ci.display_pipe, ("tail", "-50"))
        self.assertEqual(ci.program, "pytest")

    def test_operators_inside_quotes_are_not_split(self):
        parts = tc._split_operators("grep 'a && b | c' file; echo \"x || y\"")
        self.assertEqual([t for _, t in parts], ["grep 'a && b | c' file", 'echo "x || y"'])

    def test_redirections_are_stripped(self):
        self.assertEqual(tc._argv("pytest -q 2>&1 > out.txt 2>/dev/null"), ["pytest", "-q"])


# ---------------------------------------------------------------- gates

class TestGates(HomeMixin, unittest.TestCase):
    def test_net_win_gate_small_input_is_raw_exactly(self):
        raw = ("tests/test_a.py ..                                     [100%]\n"
               "2 passed in 0.01s\n")
        res = self.run_c(raw, "pytest", 0)
        self.assertFalse(res.applied)
        self.assertEqual(res.text, raw)
        self.assertEqual(self.stored(), [])

    def test_net_win_counts_every_added_byte(self):
        raw = pytest_v_output()
        res = self.run_c(raw, "pytest -v", 1)
        self.assertTrue(res.applied, res.reason)
        self.assertEqual(res.out_tokens, tc.count_tokens(res.text)[0])
        self.assertEqual(res.raw_tokens, tc.count_tokens(raw)[0])
        need = max(tc.MIN_SAVED_TOKENS, -(-res.raw_tokens // 10))
        self.assertGreaterEqual(res.raw_tokens - res.out_tokens, need)

    def test_net_win_threshold_is_enforced(self):
        raw = pytest_v_output()
        old = tc.MIN_SAVED_TOKENS
        try:
            tc.MIN_SAVED_TOKENS = 10 ** 6
            res = self.run_c(raw, "pytest -v", 1)
        finally:
            tc.MIN_SAVED_TOKENS = old
        self.assertFalse(res.applied)
        self.assertTrue(res.reason.startswith("net_win"))
        self.assertEqual(res.text, raw)
        self.assertEqual(self.stored(), [])

    def _with_kind(self, fn):
        old = tc._KINDS["pytest"]
        tc._KINDS["pytest"] = fn
        return old

    def test_anchor_gate_fails_closed(self):
        raw = pytest_v_output()

        def drop_error_lines(ctx):
            plan = tc._Plan(len(ctx.lines))
            for i, l in enumerate(ctx.lines):
                if l.startswith("E   ") and "where" in l:
                    plan.elide([i], "lines")
                else:
                    plan.keep(i)
            return tc._candidate_from_plan(ctx, plan, "pytest")
        old = self._with_kind(drop_error_lines)
        try:
            res = self.run_c(raw, "pytest -v", 1)
        finally:
            tc._KINDS["pytest"] = old
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "anchor_gate")
        self.assertTrue(any(m.startswith("error_line:") for m in res.missing))
        self.assertEqual(res.text, raw)

    def test_structure_gate_rejects_altered_lines(self):
        raw = pytest_v_output()

        def rewrite(ctx):
            out = [l.replace("assert", "check") for l in ctx.lines[:-1]] + ["[tokenme: 1 lines elided L1]"]
            return tc.Candidate("\n".join(out), True, "pytest")
        old = self._with_kind(rewrite)
        try:
            res = self.run_c(raw, "pytest -v", 1)
        finally:
            tc._KINDS["pytest"] = old
        self.assertFalse(res.applied)
        self.assertTrue(res.reason.startswith("structure_gate"), res.reason)

    def test_structure_gate_rejects_wrong_counts(self):
        raw = pytest_v_output()

        def miscount(ctx):
            out = [ctx.lines[0], "[tokenme: 3 lines elided L2-4]"] + ctx.lines[3:]
            return tc.Candidate("\n".join(out), True, "pytest")
        old = self._with_kind(miscount)
        try:
            res = self.run_c(raw, "pytest -v", 1)
        finally:
            tc._KINDS["pytest"] = old
        self.assertFalse(res.applied)
        self.assertIn("count mismatch", res.reason)

    def test_internal_error_is_raw(self):
        def boom(ctx):
            raise ValueError("boom")
        old = self._with_kind(boom)
        try:
            res = self.run_c(pytest_v_output(), "pytest", 1)
        finally:
            tc._KINDS["pytest"] = old
        self.assertFalse(res.applied)
        self.assertTrue(res.reason.startswith("internal_error"))

    def test_format_mismatch_is_passthrough(self):
        raw = "this is not pytest output\n" * 50
        res = self.run_c(raw, "pytest", 1)
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "format_mismatch:pytest")

    def test_marker_lengths_within_budget(self):
        markers = [tc._elide_marker(list(range(10, 99999)), "PASSED lines"),
                   tc._elide_marker([3, 9, 12000], "passing lines"),
                   tc._footer("123456789012"),
                   "[tokenme: \u00d7123456 L1-999999]",
                   "[tokenme: +12345 more within L10-99999]",
                   "    " + tc._elide_marker(list(range(100, 160)), "lines"),
                   "[tokenme table @t12 rows=100000]"]
        for m in markers:
            with self.subTest(m=m):
                self.assertLessEqual(tc.count_tokens(m)[0], 20)


# ---------------------------------------------------------------- idempotence / determinism

class TestIdempotence(HomeMixin, unittest.TestCase):
    CASES = [
        (pytest_v_output, "pytest -v", 1), (cargo_output, "cargo test", 101), (git_log_output, "git log", 0),
        (diff_output, "git diff -U50", 0), (grep_output, "rg -n unwrap_or", 0), (log_output, "docker logs api", 0),
        (users_json, "curl -s x", 0),
    ]

    def test_compress_twice_is_stable(self):
        for make, cmd, code in self.CASES:
            with self.subTest(cmd=cmd):
                raw = make()
                once = self.run_c(raw, cmd, code)
                self.assertTrue(once.applied, "%s: %s" % (cmd, once.reason))
                twice = self.run_c(once.text, cmd, code)
                self.assertEqual(twice.text, once.text)

    def test_passthrough_is_stable(self):
        raw = "hello\n"
        self.assertEqual(self.run_c(self.run_c(raw, "echo hello").text, "echo hello").text, raw)

    def test_dev_corpus_idempotent(self):
        man = HERE / "dev_manifest.json"
        if not man.exists():
            self.skipTest("no dev manifest")
        data = json.loads(man.read_text(encoding="utf-8"))
        seen = 0
        for fx in data["fixtures"]:
            root, rel = fx["path"].split("/", 1)
            p = Path(data["roots"][root]) / rel
            if not p.exists():
                continue
            seen += 1
            raw = p.read_bytes()
            out1, _ = tc.compress_bytes(raw, fx["command"], fx.get("exit"), home=self.home)
            out2, _ = tc.compress_bytes(out1, fx["command"], fx.get("exit"), home=self.home)
            self.assertEqual(out1, out2, fx["id"])
        if not seen:
            self.skipTest("dev corpus not present")

    def test_deterministic_across_hash_seeds(self):
        raw = log_output().encode()
        outs = []
        for seed in ("1", "2"):
            env = dict(os.environ, PYTHONHASHSEED=seed, TOKENME_HOME=self.home)
            cp = subprocess.run([sys.executable, SCRIPT, "--command", "docker logs api", "--exit-code", "0"],
                                input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            outs.append(cp.stdout)
        self.assertEqual(outs[0], outs[1])
        self.assertNotEqual(outs[0], raw)


# ---------------------------------------------------------------- recall

class TestRecall(HomeMixin, unittest.TestCase):
    def test_roundtrip_byte_exact_with_crlf_bom_and_invalid_utf8(self):
        raw = b"\xef\xbb\xbf" + cargo_output().replace("\n", "\r\n").encode() + b"tail \xff\xfe bytes"
        out, res = tc.compress_bytes(raw, "cargo test", 101, home=self.home)
        self.assertTrue(res.applied, res.reason)
        self.assertIsNotNone(res.recall_id)
        self.assertEqual(tc.recall(res.recall_id, home=self.home), raw)
        self.assertIn(res.recall_id.encode(), out)
        sha = hashlib.sha256(raw).hexdigest()
        self.assertEqual(tc.recall(sha, home=self.home), raw)

    def test_line_slices(self):
        raw = cargo_output().encode()
        res = tc.compress(raw, "cargo test", 101, home=self.home)
        lines = raw.split(b"\n")
        self.assertEqual(tc.recall(res.recall_id, "2:4", home=self.home), b"\n".join(lines[1:4]) + b"\n")
        self.assertEqual(tc.recall(res.recall_id, ":1", home=self.home), lines[0] + b"\n")
        self.assertEqual(tc.recall(res.recall_id, "1:", home=self.home), raw)
        with self.assertRaises(ValueError):
            tc.recall(res.recall_id, "5:2", home=self.home)

    def test_markers_point_at_the_right_lines(self):
        raw = cargo_output()
        res = self.run_c(raw, "cargo test", 101)
        raw_lines = raw.split("\n")
        for m in re.finditer(r"\[tokenme: (\d+) [^\]]*? elided L(\d+)-(\d+)\]", res.text):
            n, a, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
            self.assertEqual(n, b - a + 1)
            got = tc.recall(res.recall_id, "%d:%d" % (a, b), home=self.home).decode()
            self.assertEqual(got, "\n".join(raw_lines[a - 1:b]) + "\n")

    def test_content_addressed_single_entry(self):
        raw = cargo_output()
        r1 = self.run_c(raw, "cargo test", 101)
        r2 = self.run_c(raw, "cargo test", 101)
        self.assertEqual(r1.recall_id, r2.recall_id)
        self.assertEqual(len(self.stored()), 1)

    def test_corrupt_entry_detected(self):
        res = self.run_c(cargo_output(), "cargo test", 101)
        p = next((Path(self.home) / "recall").glob("*.bin"))
        p.write_bytes(b"tampered")
        with self.assertRaises(KeyError):
            tc.recall(res.recall_id, home=self.home)

    def test_cli_recall_and_unknown_id(self):
        raw = cargo_output().encode()
        env = dict(os.environ, TOKENME_HOME=self.home)
        cp = subprocess.run([sys.executable, SCRIPT, "--command", "cargo test", "--exit-code", "101", "--stats"],
                            input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        stats = json.loads(cp.stderr.decode().strip().splitlines()[-1])
        self.assertTrue(stats["applied"])
        cp2 = subprocess.run([sys.executable, SCRIPT, "--recall", stats["recall_id"]],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.assertEqual(cp2.returncode, 0)
        self.assertEqual(cp2.stdout, raw)
        cp3 = subprocess.run([sys.executable, SCRIPT, "--recall", "000000000000"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.assertEqual(cp3.returncode, 2)

    def test_item_cap_fails_closed(self):
        os.environ["TOKENME_RECALL_ITEM_MAX"] = "100"
        try:
            raw = cargo_output()
            res = self.run_c(raw, "cargo test", 101)
        finally:
            del os.environ["TOKENME_RECALL_ITEM_MAX"]
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "recall_item_cap")
        self.assertEqual(res.text, raw)
        self.assertEqual(self.stored(), [])

    def test_total_cap_fails_closed(self):
        first = self.run_c(cargo_output(), "cargo test", 101)
        self.assertTrue(first.applied)
        os.environ["TOKENME_RECALL_MAX_BYTES"] = "10"
        try:
            raw = pytest_v_output()
            res = self.run_c(raw, "pytest -v", 1)
        finally:
            del os.environ["TOKENME_RECALL_MAX_BYTES"]
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "recall_total_cap")
        self.assertEqual(len(self.stored()), 1)


# ---------------------------------------------------------------- secrets

class TestSecrets(HomeMixin, unittest.TestCase):
    SECRETS = [
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "aws_access_key_id = AKIAABCDEFGHIJKLMNOP",
        "token ghp_" + "a1B2" * 9,
        "SLACK=xoxb-1234567890-abcdefghij",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    ]

    def test_patterns(self):
        for s in self.SECRETS:
            with self.subTest(s=s[:20]):
                self.assertTrue(tc.looks_secret(s))
        for s in ["AKIA[0-9A-Z]{16}", "eyJhbGciOi...", "-----BEGIN [A-Z ]*PRIVATE KEY-----", "ghp_short"]:
            self.assertFalse(tc.looks_secret(s), s)

    def test_lossy_output_with_secret_is_raw_and_not_persisted(self):
        for s in self.SECRETS:
            with self.subTest(s=s[:20]):
                raw = cargo_output().replace("  left: 1", "  left: " + s, 1)
                res = self.run_c(raw, "cargo test", 101)
                self.assertFalse(res.applied)
                self.assertEqual(res.reason, "secret")
                self.assertEqual(res.text, raw)
                self.assertEqual(self.stored(), [])

    def test_store_raw_refuses_secret_directly(self):
        rid, why = tc.store_raw(b"key AKIAABCDEFGHIJKLMNOP here", home=self.home)
        self.assertIsNone(rid)
        self.assertEqual(why, "secret")


# ---------------------------------------------------------------- masked / failing exits

class TestMaskedExit(HomeMixin, unittest.TestCase):
    def test_tail_cut_pytest_keeps_partial_failure_block_and_summary(self):
        full = pytest_v_output(n=60, fails=(10, 59))
        tail = "\n".join(full.split("\n")[-31:])  # what `| tail -30` leaves (starts mid-block)
        res = self.run_c(tail, "pytest -q 2>&1 | tail -30", 0)
        kept = set(res.text.split("\n"))
        for l in tail.split("\n"):
            if l and "PASSED" not in l:
                self.assertIn(l, kept)
        self.assertIn("========================= 2 failed, 58 passed in 1.23s =========================", kept)

    def test_failure_blocks_atomic_regardless_of_exit_code(self):
        raw = pytest_v_output()
        for code in (0, 1, None):
            with self.subTest(code=code):
                res = self.run_c(raw, "pytest -v", code)
                self.assertTrue(res.applied)
                block = raw.split("= FAILURES =")[1]
                for l in block.split("\n")[1:]:
                    if l:
                        self.assertIn(l, res.text.split("\n"))

    def test_generic_masked_keeps_longer_tail(self):
        lines = ["step %d: processed record id=%d status=ok" % (i, 1000 + i) for i in range(200)]
        raw = "\n".join(lines) + "\n"
        quiet = self.run_c(raw, "./job.sh", 0)
        masked = self.run_c(raw, "./job.sh || true", 0)
        unknown = self.run_c(raw, "./job.sh", None)
        tail_q = [l for l in quiet.text.split("\n") if l.startswith("step")][-tc.GENERIC_TAIL:]
        self.assertEqual(tail_q, lines[-tc.GENERIC_TAIL:])
        for r in (masked, unknown):
            shown = [l for l in r.text.split("\n") if l.startswith("step")]
            self.assertEqual(shown[-tc.GENERIC_TAIL_FAILING:], lines[-tc.GENERIC_TAIL_FAILING:])

    def test_summary_without_failures_but_nonzero_exit_keeps_error_lines(self):
        raw = cargo_output(fails=()).replace("error: test failed, to rerun pass `--lib`", "")
        raw += "error: coverage threshold 90% not met (84%)\n"
        res = self.run_c(raw, "cargo test", 101)
        self.assertIn("error: coverage threshold 90% not met (84%)", res.text)


# ---------------------------------------------------------------- kinds

class TestKinds(HomeMixin, unittest.TestCase):
    def assert_subsequence(self, out, raw_lines):
        j = 0
        for l in out.split("\n"):
            if tc._MARKER_LINE_RE.match(l):
                continue
            while j < len(raw_lines) and raw_lines[j] != l:
                j += 1
            self.assertLess(j, len(raw_lines), "line not from raw: %r" % l)
            j += 1

    def test_pytest_v(self):
        raw = pytest_v_output()
        res = self.run_c(raw, "pytest -v", 1)
        self.assertTrue(res.applied, res.reason)
        self.assertNotIn("test_case_000 PASSED", res.text)
        self.assertIn("tests/test_mod.py::test_case_010 FAILED", res.text)
        self.assertIn("FAILED tests/test_mod.py::test_case_040 - assert 40 == 41", res.text)
        self.assertIn("tests/test_mod.py:140: AssertionError", res.text)
        self.assertRegex(res.text, r"\[tokenme: \d+ PASSED lines elided L\d+-\d+\]")
        self.assert_subsequence(res.text, raw.split("\n"))
        self.assertEqual(res.anchors_kept, res.anchors_total)

    def test_cargo(self):
        raw = cargo_output()
        res = self.run_c(raw, "cargo test", 101)
        self.assertTrue(res.applied, res.reason)
        self.assertIn("[tokenme: 15 build lines elided L1-15]", res.text)
        for keep in ("test mod_2::tests::case_7 ... FAILED", "---- mod_0::tests::case_50 stdout ----",
                     "thread 'mod_2::tests::case_7' panicked at src/mod_2.rs:17:5:",
                     "test result: FAILED. 78 passed; 2 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.50s",
                     "error: test failed, to rerun pass `--lib`", "app-0123abcd4567ef89"):
            self.assertIn(keep, res.text)
        self.assertNotIn("case_8 ... ok", res.text)

    def test_generic_test_runner_needs_summary(self):
        lines = ["PASS: test_%d in %dms" % (i, i) for i in range(100)] + ["FAIL: test_x expected 1 got 2"]
        no_summary = "\n".join(lines) + "\n"
        self.assertFalse(self.run_c(no_summary, "./runtests", 1).applied)
        with_summary = no_summary + "1 of 101 failed\n"
        res = self.run_c(with_summary, "./runtests", 1)
        self.assertTrue(res.applied, res.reason)
        self.assertIn("FAIL: test_x expected 1 got 2", res.text)
        self.assertIn("1 of 101 failed", res.text)
        self.assertIn("[tokenme: 100 passing lines elided L1-100]", res.text)

    def test_go_test_v(self):
        L = []
        for i in range(60):
            L += ["=== RUN   TestCase%d" % i, "--- PASS: TestCase%d (0.00s)" % i]
        L += ["=== RUN   TestBroken", "    broken_test.go:12: expected 3, got 1", "--- FAIL: TestBroken (0.01s)",
              "FAIL", "FAIL\texample.com/pkg\t0.120s"]
        raw = "\n".join(L) + "\n"
        res = self.run_c(raw, "go test -v ./...", 1)
        self.assertTrue(res.applied, res.reason)
        for keep in L[-4:]:
            self.assertIn(keep, res.text)
        self.assertNotIn("--- PASS", res.text)

    def test_git_status(self):
        raw = ("On branch main\nYour branch is up to date with 'origin/main'.\n\nChanges to be committed:\n"
               "  (use \"git restore --staged <file>...\" to unstage)\n"
               + "".join("\tnew file:   src/added_%d.py\n" % i for i in range(3)) +
               "\nChanges not staged for commit:\n"
               "  (use \"git add <file>...\" to update what will be committed)\n"
               "  (use \"git restore <file>...\" to discard changes in working directory)\n"
               + "".join("\tmodified:   src/file_%d.py\n" % i for i in range(5)) +
               "\nUntracked files:\n  (use \"git add <file>...\" to include in what will be committed)\n"
               + "".join("\tnotes_%d.md\n" % i for i in range(3)) +
               "\nno changes added to commit (use \"git add\" and/or \"git commit -a\")\n")
        res = self.run_c(raw, "git status", 0)
        self.assertTrue(res.applied, res.reason)
        for i in range(5):
            self.assertIn("\tmodified:   src/file_%d.py" % i, res.text)
        for i in range(3):
            self.assertIn("\tnotes_%d.md" % i, res.text)
        self.assertNotIn("(use \"git restore", res.text)
        short = " M src/a.py\n?? b.txt\n"
        self.assertFalse(self.run_c(short, "git status --short", 0).applied)

    def test_git_log_keeps_every_header(self):
        raw = git_log_output()
        res = self.run_c(raw, "git log -12", 0)
        self.assertTrue(res.applied, res.reason)
        out = res.text.split("\n")
        for l in raw.split("\n"):
            if l.startswith(("commit ", "Author: ", "Date: ")) or l.startswith("    feat:"):
                self.assertIn(l, out)
        self.assertIn("    Reverts 0123abcd4567 which broke src/app.py:42 on main.", out)
        self.assertNotIn("Co-Authored-By", res.text)
        self.assertRegex(res.text, r"    \[tokenme: \d+ lines elided L\d+-\d+\]")

    def test_git_log_other_formats_passthrough(self):
        oneline = "".join("%s feat: %d\n" % (hashlib.sha1(str(i).encode()).hexdigest()[:7], i) for i in range(40))
        self.assertFalse(self.run_c(oneline, "git log --oneline", 0).applied)
        patch = git_log_output(3) + "\n" + diff_output()
        self.assertFalse(self.run_c(patch, "git log -p", 0).applied)

    def test_git_diff_never_alters_change_lines(self):
        for crlf in (False, True):
            with self.subTest(crlf=crlf):
                raw = diff_output(40, crlf=crlf)
                res = self.run_c(raw, "git diff -U50", 0)
                self.assertTrue(res.applied, res.reason)
                raw_lines = raw.split("\n")
                out_lines = res.text.split("\n")
                changed = [l for l in raw_lines if l[:1] in ("+", "-", "@", "d", "i")]
                self.assertEqual([l for l in out_lines if l[:1] in ("+", "-", "@", "d", "i")], changed)
                m = re.search(r"\[tokenme: (\d+) unchanged context lines elided L(\d+)-(\d+)\]", res.text)
                self.assertIsNotNone(m)
                self.assertEqual(int(m.group(1)), 40 - 2 * tc.DIFF_KEEP_CONTEXT)
                self.assert_subsequence(res.text, raw_lines)

    def test_git_diff_default_context_and_bad_counts_passthrough(self):
        self.assertFalse(self.run_c(diff_output(4), "git diff", 0).applied)
        bad = diff_output(40).replace("@@ -10,", "@@ -10,9", 1)
        res = self.run_c(bad, "git diff", 0)
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "format_mismatch:git_diff")
        self.assertEqual(self.run_c(diff_output(4), "git diff", 0).reason, "nothing_to_drop:git_diff")

    def test_grep_groups_with_exact_counts(self):
        raw = grep_output()
        res = self.run_c(raw, "rg -n unwrap_or", 0)
        self.assertTrue(res.applied, res.reason)
        self.assertIn("src/alpha.py (50)", res.text)
        self.assertIn("src/beta.py (3)", res.text)
        self.assertIn("tests/gamma_test.py (12)", res.text)
        self.assertIn("[tokenme: +42 more L9-50]", res.text)
        self.assertIn("[tokenme: +4 more L62-65]", res.text)
        self.assertIn("10:    value = thing.unwrap_or(0)", res.text)
        self.assertIsNone(tc._verify_grep(tc.Ctx(raw, raw[:-1].split("\n"), raw[:-1].split("\n"), True,
                                                 tc.parse_command("rg -n x"), 0, False), res.text[:res.text.rindex("\n[tokenme: recall")]))

    def test_grep_context_output_passthrough(self):
        raw = "src/a.py-1-ctx\nsrc/a.py:2:hit\n--\nsrc/b.py-9-ctx\nsrc/b.py:10:hit\n" * 20
        self.assertFalse(self.run_c(raw, "grep -rn -C1 hit", 0).applied)

    def test_log_errors_verbatim_templates_exact(self):
        raw = log_output()
        res = self.run_c(raw, "docker logs api", 0)
        self.assertTrue(res.applied, res.reason)
        out = res.text.split("\n")
        for l in raw.split("\n"):
            if " ERROR " in l or " WARN " in l or l.startswith(("Traceback", "  File", "    raise", "app.db")):
                self.assertIn(l, out)
        groups = [int(m.group(1)) for m in re.finditer(r"\[tokenme: \u00d7(\d+) ", res.text)]
        shown = [l for l in out if l and not tc._MARKER_LINE_RE.match(l)]
        self.assertEqual(sum(groups) + len(shown), len(raw.split("\n")) - 1)
        self.assertIn("status=200", res.text)

    def test_generic_rle_identical_warnings_but_never_errors(self):
        raw = ("warning: unused variable `tmp`\n" * 40) + ("ERROR: disk full\n" * 5) + "done\n"
        res = self.run_c(raw, "./build.sh", 1)
        self.assertTrue(res.applied, res.reason)
        m = re.search(r"\[tokenme: (\d+) identical lines elided L2-(\d+)\]", res.text)
        self.assertIsNotNone(m)
        shown = res.text.count("warning: unused variable `tmp`")
        self.assertEqual(int(m.group(1)) + shown, 40)       # exact multiplicity preserved
        self.assertGreaterEqual(shown, 2)                    # first copy + protected tail copies
        self.assertEqual(res.text.count("ERROR: disk full"), 5)

    def test_generic_never_collapses_numeric_rows_or_binary(self):
        rows = "".join("%d %d.5 %d\n" % (i, i * i, i * 7) for i in range(200))
        self.assertFalse(self.run_c(rows, "./calc", 0).applied)
        blob = "a\x00b\x00c\n" * 500
        res = self.run_c(blob, "./dump", 0)
        self.assertEqual(res.reason, "binary")

    def test_traceback_is_atomic(self):
        tb = ["Traceback (most recent call last):", '  File "/x/a.py", line 3, in <module>', "    main()",
              '  File "/x/a.py", line 2, in main', "    raise ValueError('bad')", "ValueError: bad"]
        raw = "\n".join(["working on item %d" % i for i in range(80)] + tb) + "\n"
        res = self.run_c(raw, "python a.py", 1)
        self.assertTrue(res.applied, res.reason)
        self.assertIn("\n".join(tb), res.text)

    def test_json_minify_and_table_roundtrip(self):
        raw = users_json()
        res = self.run_c(raw, "curl -s https://api/users", 0)
        self.assertTrue(res.applied, res.reason)
        self.assertFalse(res.lossy)
        self.assertIn("[tokenme table @t1 rows=30]", res.text)
        self.assertEqual(tc.decode_json_output(res.text), tc.decode_json_output(raw))
        self.assertIn("1.10", res.text)  # literal number text preserved
        self.assertEqual(self.stored(), [])

    def test_json_nonuniform_minify_only_and_literals(self):
        bulk = [{"x": i, "nested": {"y": [i, i + 1]}, "tags": ["t"] * (i % 3)} for i in range(25)]
        raw = ('{\n    "a": [1, {"b": 2}],\n    "big": 1E400,\n    "n": [1.10, 2.50, -0.0],\n    "bulk": '
               + json.dumps(bulk, indent=4) + '\n}\n')
        json.loads(raw)  # valid json
        padded = raw
        res = self.run_c(padded, "cat x.json", 0)
        self.assertTrue(res.applied, res.reason)
        self.assertNotIn("tokenme table", res.text)
        self.assertIn("1E400", res.text)
        self.assertIn("1.10", res.text)
        self.assertEqual(tc.decode_json_output(res.text), tc.decode_json_output(padded))

    def test_json_placeholder_collision_disables_table(self):
        rows = [{"k": "@t1", "v": i} for i in range(20)]
        raw = json.dumps(rows, indent=2) + "\n"
        res = self.run_c(raw, "cat x.json", 0)
        self.assertTrue(res.applied)
        self.assertNotIn("tokenme table", res.text)
        self.assertEqual(tc.decode_json_output(res.text), tc.decode_json_output(raw))

    def test_file_reads_and_prose_passthrough(self):
        src = "def f(x):\n    return x + 1\n" * 200
        for cmd in ("cat src/f.py", "head -n 400 src/f.py", "Read src/f.py", "bat README.md"):
            with self.subTest(cmd=cmd):
                res = self.run_c(src, cmd, 0)
                self.assertFalse(res.applied)
                self.assertEqual(res.text, src)

    def test_ansi_is_normalised_but_raw_recallable(self):
        raw = "".join("\x1b[32mDownloading\x1b[0m crate-%d v0.%d.0 ... %d%%\r\n" % (i, i, i) for i in range(80))
        raw += "error: failed to fetch crate-81\r\n"
        res = self.run_c(raw, "./fetch.sh", 1)
        self.assertTrue(res.applied, res.reason)
        self.assertNotIn("\x1b[", res.text)
        self.assertIn("error: failed to fetch crate-81", res.text)
        self.assertEqual(tc.recall(res.recall_id, home=self.home), raw.encode())


# ---------------------------------------------------------------- compatibility / CLI

class TestCompat(unittest.TestCase):
    def test_python38_grammar(self):
        src = Path(SCRIPT).read_text(encoding="utf-8")
        ast.parse(src, feature_version=(3, 8))
        self.assertIn("from __future__ import annotations", src)

    def test_no_39_plus_apis(self):
        src = Path(SCRIPT).read_text(encoding="utf-8")
        for api in (".removeprefix(", ".removesuffix(", "functools.cache(", "strict=True", "math.lcm(",
                    "str | None", "int | None"):
            self.assertNotIn(api, src.replace("# ", ""), api)

    def test_stdlib_only_imports(self):
        tree = ast.parse(Path(SCRIPT).read_text(encoding="utf-8"))
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods.add(node.module.split(".")[0])
        allowed = {"__future__", "argparse", "hashlib", "json", "math", "os", "re", "shlex", "sys", "tempfile",
                   "time", "dataclasses", "pathlib", "typing", "tiktoken", "tokenme"}
        self.assertLessEqual(mods, allowed)

    def test_cli_passthrough_is_byte_exact(self):
        raw = b"plain \xff output\r\nwith crlf\r\n"
        with tempfile.TemporaryDirectory() as home:
            cp = subprocess.run([sys.executable, SCRIPT, "--command", "echo x"], input=raw,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=dict(os.environ, TOKENME_HOME=home))
        self.assertEqual(cp.returncode, 0)
        self.assertEqual(cp.stdout, raw)

    def test_token_counter_label(self):
        n, method = tc.count_tokens("hello world")
        self.assertGreater(n, 0)
        self.assertIn(method, ("tiktoken:o200k_base", "~est"))


if __name__ == "__main__":
    unittest.main()
