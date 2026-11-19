"""P3-2 acceptance: host-aware exit inference, masked exits, never-compressed
inputs, foreign passthrough, and patch/log fidelity (git apply, 30 commits).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from ._compsupport import (HomeMixin, cargo_output, git_log_output, pytest_v_output)

from tokenme import compress as tc  # noqa: E402
from tokenme.compress import gates  # noqa: E402
from tokenme.compress.kinds import pytest as pytest_kind  # noqa: E402
from tokenme.compress.patterns import FILELINE_RE  # noqa: E402

_FAIL_LINE = re.compile(r"FAILED|---- \S+ stdout ----|panicked at|^FAILED |::\S+ FAILED")


def _failure_facts(raw: str):
    """Failing test ids, file:line and panic locations of a test output."""
    lines = raw.split("\n")
    must_lines = [l for l in lines if _FAIL_LINE.search(l)]
    filelines = sorted({m.group(0) for l in lines for m in FILELINE_RE.finditer(l)})
    return must_lines, filelines



# These tests pin the safe level's contracts (verbatim headers and source
# context, atomic failure blocks, `git apply` on compressed diffs, gates that
# fail closed). The default level is digest (tests/compress/test_digest.py),
# so the whole module runs at the safe level.
_LEVEL_PATCH = None


def setUpModule():
    global _LEVEL_PATCH
    from unittest import mock as _mock
    _LEVEL_PATCH = _mock.patch.dict(os.environ, {"TOKENME_COMPRESS_LEVEL": "safe"})
    _LEVEL_PATCH.start()


def tearDownModule():
    _LEVEL_PATCH.stop()

class TestMaskedExit(HomeMixin, unittest.TestCase):
    """test_masked_exit: masked or unknown status keeps every failure fact."""

    def _check(self, raw, command, exit_code, host_event):
        res = self.run_c(raw, command, exit_code, host_event=host_event, kinds=None)
        self.assertTrue(res.failure_mode, command)
        out_lines = set(res.text.split("\n"))
        must_lines, filelines = _failure_facts(raw)
        self.assertTrue(must_lines, "fixture has no failure lines")
        for l in must_lines:
            self.assertIn(l, out_lines, "%s: lost %r" % (command, l))
        body = "\n".join(l for l in res.text.split("\n") if not gates.is_marker_line(l))
        for fl in filelines:
            self.assertIn(fl, body, "%s: lost %s" % (command, fl))
        return res

    def test_masked_exit_cargo_or_true(self):
        res = self._check(cargo_output(), "cargo test || true", 0, "PostToolUse")
        self.assertTrue(res.applied, res.reason)       # ok lines still go
        self.assertNotIn("case_8 ... ok", res.text)
        self.assertIn("Compiling dep0 v0.0.0", res.text)   # failure mode: build lines stay

    def test_masked_exit_pytest_tail_without_pipefail(self):
        full = pytest_v_output(n=60, fails=(10, 40, 58))
        tail = "\n".join(full.split("\n")[-6:])          # `| tail -5` plus the final newline
        self._check(tail, "pytest -v | tail -5", 0, "PostToolUse")

    def test_masked_exit_set_plus_e_script(self):
        self._check(cargo_output(), "set +e; cargo test; echo finished", 0, "PostToolUse")

    def test_masked_exit_missing_exit_code(self):
        res = self._check(pytest_v_output(), "pytest -v", None, None)
        self.assertIsNone(res.exit_code)


class TestExitInference(HomeMixin, unittest.TestCase):
    """test_exit_inference: PostToolUse without masking means exit 0."""

    def test_exit_inference_post_tool_use_elides_pass_lines(self):
        raw = pytest_v_output(n=60, fails=())
        res = self.run_c(raw, "pytest -v", None, host_event="PostToolUse", kinds=None)
        self.assertTrue(res.applied, res.reason)
        self.assertEqual(res.exit_code, 0)
        self.assertFalse(res.failure_mode)
        self.assertNotIn("test_case_059 PASSED", res.text)   # the tail's pass lines go too

    def test_exit_inference_unknown_keeps_failure_mode_tail(self):
        raw = pytest_v_output(n=60, fails=())
        res = self.run_c(raw, "pytest -v", None, kinds=None)
        self.assertTrue(res.failure_mode)
        self.assertIsNone(res.exit_code)
        out = res.text.split("\n")
        tail = raw[:-1].split("\n")[-pytest_kind.FAILURE_TAIL:]
        for l in tail:
            self.assertIn(l, out)
        self.assertIn(tail[-1], out)
        self.assertIn("test_case_059 PASSED", res.text)
        # the header stays in failure mode: only strict-noise pass lines go
        self.assertIn("rootdir: /work/app", res.text)

    def test_exit_inference_masked_post_tool_use_is_not_exit_0(self):
        raw = pytest_v_output(n=60, fails=())
        res = self.run_c(raw, "pytest -v || true", None, host_event="PostToolUse", kinds=None)
        self.assertIsNone(res.exit_code)
        self.assertTrue(res.failure_mode)

    def test_exit_inference_failure_event_is_non_zero(self):
        res = self.run_c(cargo_output(), "cargo test", None, host_event="PostToolUseFailure", kinds=None)
        self.assertEqual(res.exit_code, 1)
        self.assertFalse(res.failure_mode)

    def test_host_cap_refuses_an_output_the_host_would_cut(self):
        raw = pytest_v_output()
        res = self.run_c(raw, "pytest -v", 1, host_cap_chars=50)
        self.assertFalse(res.applied)
        self.assertTrue(res.reason.startswith("host_cap"), res.reason)
        self.assertEqual(self.stored(), [])

    def test_token_counter_is_used_for_the_net_win_gate(self):
        raw = pytest_v_output()
        res = self.run_c(raw, "pytest -v", 1, token_counter=lambda t: (len(t), "chars"))
        self.assertTrue(res.applied, res.reason)
        self.assertEqual(res.method, "chars")
        self.assertEqual(res.raw_tokens, len(raw))


class TestNeverCompress(HomeMixin, unittest.TestCase):
    """test_never_compress: reads, listings, prose and stderr stay byte-identical."""

    def test_never_compress(self):
        src = "def f(x):\n    return x + 1\n" * 200
        listing = "".join("-rw-r--r--  1 dev dev  %5d Nov  1 10:00 file_%03d.py\n" % (i * 7, i)
                          for i in range(200))
        tree = "".join("./src/pkg_%d/module_%d.py\n" % (i % 9, i) for i in range(300))
        prose = ("TokenMe keeps raw output unless a kind recognises the whole input. " * 4 + "\n") * 60
        cases = [(src, "cat src/f.py"), (src, "Read src/f.py"), (src, "head -n 400 src/f.py"),
                 (listing, "ls -la"), (tree, "find . -name '*.py'"), (tree, "tree -f"),
                 (prose, "cat NOTES.md"), (prose, "less README.md")]
        for raw, cmd in cases:
            with self.subTest(cmd=cmd):
                out, res = tc.compress_bytes(raw.encode(), cmd, 0, home=self.home, kinds=["all"])
                self.assertFalse(res.applied, res.reason)
                self.assertEqual(out, raw.encode())
        out, res = tc.compress_bytes(pytest_v_output().encode(), "pytest -v", 1, home=self.home,
                                     stream="stderr")
        self.assertEqual(res.reason, "stream:stderr")
        self.assertEqual(out, pytest_v_output().encode())
        self.assertEqual(self.stored(), [])


class TestForeignPassthrough(HomeMixin, unittest.TestCase):
    """test_foreign_passthrough: other products' output and our own markers."""

    def test_foreign_passthrough(self):
        log = git_log_output(12)
        once = self.run_c(pytest_v_output(), "pytest -v", 1)
        self.assertTrue(once.applied)
        fake = "line one\n[tokenme: 40 lines elided L2-41]\n" + cargo_output()
        cases = [(log, "rtk git log -12"), (log, "cd repo && rtk git log"),
                 (cargo_output(), "squeez cargo test"),
                 ("# squeez [cargo test]\n" + cargo_output(), "cargo test"),
                 (once.text, "pytest -v"), (fake, "cargo test"),
                 ("x [tokenme: recall 0123456789abcdef --lines A:B]\n" + log, "git log")]
        for raw, cmd in cases:
            with self.subTest(cmd=cmd, head=raw[:30]):
                out, res = tc.compress_bytes(raw.encode("utf-8"), cmd, 0, home=self.home)
                self.assertFalse(res.applied, res.reason)
                self.assertEqual(out, raw.encode("utf-8"))


def _git():
    return shutil.which("git")


@unittest.skipUnless(_git(), "git not installed")
class TestGitFidelity(HomeMixin, unittest.TestCase):

    def _git(self, repo, *args, **kw):
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=repo, GIT_AUTHOR_NAME="t",
                   GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.com", GIT_AUTHOR_DATE="2026-11-01T10:00:00Z",
                   GIT_COMMITTER_DATE="2026-11-01T10:00:00Z", LC_ALL="C")
        return subprocess.run([_git(), "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false"]
                              + list(args), cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, timeout=60, **kw)

    def _repo(self):
        repo = tempfile.mkdtemp(prefix="tm-git-", dir=self.home)
        self.assertEqual(self._git(repo, "init", "-q").returncode, 0)
        return repo

    def test_git_apply_check_on_compressed_diffs(self):
        repo = self._repo()
        old = ["line %03d of the module, unchanged text\n" % i for i in range(400)]
        variants = {
            "mid": {50: "changed fifty\n", 120: "changed one-twenty\n", 300: "changed three hundred\n"},
            "edges": {0: "changed first\n", 399: "changed last\n", 200: "changed middle\n"},
            "dense": {i: "dense change %d\n" % i for i in range(100, 400, 37)},
        }
        compressed = 0
        for name, changes in variants.items():
            with self.subTest(variant=name):
                path = os.path.join(repo, "mod_%s.txt" % name)
                with open(path, "w", newline="\n") as fh:
                    fh.writelines(old)
                self._git(repo, "add", ".")
                self._git(repo, "commit", "-q", "-m", "base " + name)
                new = [changes.get(i, l) for i, l in enumerate(old)]
                new.insert(250, "inserted line\n")
                del new[10]
                with open(path, "w", newline="\n") as fh:
                    fh.writelines(new)
                for u in ("-U30", "-U60"):
                    raw = self._git(repo, "diff", u, "--no-color").stdout
                    res = tc.compress(raw, "git diff " + u, 0, home=self.home)
                    if not res.applied:
                        self.assertTrue(res.reason.startswith(("nothing_to_drop", "net_win")), res.reason)
                        continue
                    compressed += 1
                    patch = os.path.join(self.home, "p.diff")
                    with open(patch, "wb") as fh:
                        fh.write(res.text.encode("utf-8"))
                    self._git(repo, "stash", "-q")
                    chk = self._git(repo, "apply", "--check", patch)
                    self.assertEqual(chk.returncode, 0, chk.stderr.decode() + res.text[:2000])
                    self._git(repo, "stash", "pop", "-q")
                self._git(repo, "checkout", "-q", "--", ".")
        self.assertGreater(compressed, 0)

    def test_git_log_30_commits_keeps_hashes_and_subjects(self):
        repo = self._repo()
        for i in range(30):
            with open(os.path.join(repo, "f.txt"), "a") as fh:
                fh.write("%d\n" % i)
            self._git(repo, "add", ".")
            msg = ("feat: subject number %d\n\n" % i
                   + "Body paragraph explaining change %d in detail for reviewers.\n" % i
                   + "Second body line with more rationale about why it matters.\n"
                   + "Third line so the body is long enough to elide.\n")
            self._git(repo, "commit", "-q", "-m", msg)
        raw = self._git(repo, "log", "--no-color").stdout.decode()
        res = tc.compress(raw, "git log", 0, home=self.home)
        self.assertTrue(res.applied, res.reason)
        hashes = re.findall(r"(?m)^commit ([0-9a-f]{40})", raw)
        subjects = re.findall(r"(?m)^    (feat: subject number \d+)$", raw)
        self.assertEqual((len(hashes), len(subjects)), (30, 30))
        out_lines = set(res.text.split("\n"))
        for h in hashes:
            self.assertIn("commit " + h, out_lines)
        for s in subjects:
            self.assertIn("    " + s, out_lines)


if __name__ == "__main__":
    unittest.main()
