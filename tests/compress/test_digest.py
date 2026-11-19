"""The opt-in digest level (tokenme/compress/digest.py).

Every digest must keep its facts (re-extracted from raw), round-trip
byte-exactly through the recall store, be deterministic, never be compressed
a second time, never cost more than the safe level, and stay off unless the
level is asked for.
"""
from __future__ import annotations

import os
import re
import unittest
from unittest import mock

from ._compsupport import (HomeMixin, cargo_output, diff_output, git_log_output, grep_output,
                           pytest_v_output)

from tokenme import compress as tc  # noqa: E402
from tokenme.compress import digest, recall  # noqa: E402


def ls_output():
    L = ["total 96",
         "drwxr-xr-x 1 dev staff     0 Nov  3 00:09 .",
         "drwxr-xr-x 1 dev staff     0 Nov  3 00:13 ..",
         "drwxr-xr-x 1 dev staff     0 Nov  3 00:09 analytics",
         "drwxr-xr-x 1 dev staff     0 Nov  3 00:09 cmds"]
    for i in range(30):
        L.append("-rw-r--r-- 1 dev staff %6d Nov  3 00:09 module_%02d.rs" % (1000 + 37 * i, i))
    L.append("lrwxrwxrwx 1 dev staff    12 Nov  3 00:09 current -> module_00.rs")
    return "\n".join(L) + "\n"


def git_log_stat_output(n=10):
    L = []
    for i in range(n):
        L += ["commit %040x" % (0xabc0000 + i * 7919),
              "Author: Dev %d <dev%d@example.com>" % (i, i),
              "Date:   Tue Nov %d 10:00:00 2026 +0000" % (i + 2), "",
              "    fix: change number %d" % i, "",
              "    Longer body text explaining the change number %d in detail." % i, ""]
        for f in range(4):
            L.append(" src/pkg_%d/file_%d.py | %d %s" % (i, f, 3 + f, "+" * (2 + f) + "-"))
        L += [" 4 files changed, 20 insertions(+), 4 deletions(-)", ""]
    return "\n".join(L[:-1]) + "\n"


CASES = (
    ("git_log", git_log_output(20), "git log -20", 0),
    ("git_log", git_log_stat_output(), "git log --stat -10", 0),
    ("grep", grep_output(), "rg -n unwrap_or src tests", 0),
    ("listing", ls_output(), "ls -la src", 0),
    ("pytest", pytest_v_output(), "pytest -v", 1),
    ("cargo_test", cargo_output(), "cargo test", 101),
    ("git_diff", diff_output(80), "git diff", 0),
)


class DigestLevelTest(HomeMixin, unittest.TestCase):

    def _digest(self, raw, command, code, **kw):
        return self.run_c(raw, command, code, level="digest", **kw)

    def test_each_kind_digests_and_keeps_its_facts(self):
        for kind, raw, command, code in CASES:
            with self.subTest(kind=kind, command=command):
                res = self._digest(raw, command, code)
                self.assertTrue(res.applied, res.reason)
                self.assertTrue(res.lossy)
                self.assertIsNotNone(res.recall_id)
                if not res.kind.startswith("digest:"):
                    # the safe rendering was shorter (best-of rule)
                    self.assertEqual(res.text, self.run_c(raw, command, code, level="safe").text)
                    continue
                ctx = _ctx(raw, command, code)
                for fact in digest._DIGESTS[kind][1](ctx):
                    self.assertIn(fact, res.text, "%s lost %r" % (kind, fact))

    def test_digest_facts_hold_without_the_best_of_rule(self):
        for kind, raw, command, code in CASES:
            with self.subTest(kind=kind):
                text, missing = digest.digest(kind, _ctx(raw, command, code))
                self.assertIsNotNone(text)
                self.assertEqual(missing, [])

    def test_digest_saves_more_than_safe_on_each_fixture(self):
        for kind, raw, command, code in CASES:
            with self.subTest(kind=kind, command=command):
                safe = self.run_c(raw, command, code, level="safe")
                dig = self._digest(raw, command, code)
                safe_out = safe.out_tokens if safe.applied else safe.raw_tokens or 10 ** 9
                self.assertTrue(dig.applied)
                self.assertLessEqual(dig.out_tokens, safe_out, kind)

    def test_recall_round_trip_is_byte_exact(self):
        for kind, raw, command, code in CASES:
            with self.subTest(kind=kind):
                res = self._digest(raw, command, code)
                self.assertEqual(recall.read(res.recall_id, home=self.home), raw.encode("utf-8"))

    def test_deterministic_and_never_compressed_twice(self):
        for kind, raw, command, code in CASES:
            with self.subTest(kind=kind):
                a = self._digest(raw, command, code)
                b = self._digest(raw, command, code)
                self.assertEqual(a.text, b.text)
                again = self._digest(a.text, command, code)
                self.assertFalse(again.applied)
                self.assertEqual(again.reason, "already_compressed")

    def test_digest_is_the_default(self):
        with mock.patch.dict(os.environ, {digest.LEVEL_ENV: ""}):
            res = self.run_c(ls_output(), "ls -la src", 0)
            self.assertTrue(res.applied, res.reason)
            self.assertEqual(res.kind, "digest:listing")
            self.assertEqual(digest.level(None), "digest")
        self.assertEqual(digest.level("bogus"), "digest")

    def test_default_never_digests_a_git_diff(self):
        raw = diff_output(80)
        with mock.patch.dict(os.environ, {digest.LEVEL_ENV: ""}):
            res = self.run_c(raw, "git diff", 0)
        self.assertFalse(res.kind.startswith("digest:"), res.kind)
        self.assertEqual(res.text, self.run_c(raw, "git diff", 0, level="safe").text)
        self.assertTrue(self.run_c(raw, "git diff", 0, level="digest").kind.startswith("digest:"))

    def test_env_selects_the_safe_level(self):
        with mock.patch.dict(os.environ, {digest.LEVEL_ENV: "safe"}):
            res = self.run_c(ls_output(), "ls -la src", 0)
            self.assertFalse(res.applied)
            self.assertEqual(res.reason, "kind:listing")
            res = self.run_c(git_log_output(20), "git log -20", 0)
            self.assertFalse(res.kind.startswith("digest:"))
        res = self.run_c(git_log_output(20), "git log -20", 0, level="safe")
        self.assertFalse(res.kind.startswith("digest:"))

    def test_listing_digest_only_for_ls_long_format(self):
        res = self._digest("a.py\nb.py\nc.py\n" * 40, "ls src", 0)
        self.assertFalse(res.applied)
        res = self._digest(ls_output(), "find . -type f", 0)
        self.assertFalse(res.applied)

    def test_digest_content(self):
        res = self._digest(ls_output(), "ls -la src", 0)
        self.assertIn("  dirs: analytics/, cmds/", res.text)
        self.assertIn("module_29.rs 2073", res.text)
        self.assertNotIn("rw-r--r--", res.text)
        res = self._digest(git_log_stat_output(), "git log --stat -10", 0)
        first = res.text.split("\n")[1]
        self.assertRegex(first, r"^[0-9a-f]{12} 2026-11-02 Dev 0 \| fix: change number 0 "
                                r"\[4 files \+20 -4\]$")
        self.assertIn("src/pkg_0/file_3.py", res.text)
        self.assertNotIn("Longer body text", res.text)
        res = self._digest(diff_output(80), "git diff", 0)
        self.assertIn("src/app.py (+2 -2)", res.text)
        self.assertNotIn(" ctx line 40", res.text)

    def test_git_log_stat_keeps_every_changed_path(self):
        raw = git_log_stat_output(6).replace(
            "    Longer body text explaining the change number",
            "    First body line.\n    Second body line.\n    Third body line.\n"
            "    Longer body text explaining the change number").replace(
            " 4 files changed, 20 insertions(+), 4 deletions(-)",
            "\n".join(" src/wide/extra_%02d.py | 1 +" % k for k in range(30))
            + "\n 34 files changed, 50 insertions(+), 4 deletions(-)", 1)
        paths = [l.split("|")[0].strip() for l in raw.split("\n") if "|" in l]
        self.assertGreater(len(paths), 50)
        stat_lines = [l for l in raw.split("\n") if "|" in l]
        for lvl in ("safe", "digest"):
            with self.subTest(level=lvl):
                res = self.run_c(raw, "git log --stat -6", 0, level=lvl)
                # safe may pass raw through (net-win); either way no path is lost
                self.assertTrue(res.applied or lvl == "safe", res.reason)
                for p in paths:
                    self.assertIn(p, res.text)
                if lvl == "safe":
                    for l in stat_lines:
                        self.assertIn(l, res.text.split("\n"))
                if res.applied:
                    self.assertNotIn("Longer body text", res.text)
        self.assertIn("src/wide/extra_29.py", digest._facts_git_log(raw.split("\n")))

    def test_safe_level_keeps_stat_lines_verbatim(self):
        L = []
        for i in range(8):
            L += ["commit %040x" % (i + 1), "Author: A <a@example.com>",
                  "Date:   Tue Nov 3 10:00:00 2026 +0000", "", "    subject %d" % i, ""]
            L += ["    body line %d of a long message about nothing in particular" % k
                  for k in range(12)]
            L += [""] + [" src/p%d/f%d.py | 3 ++-" % (i, f) for f in range(5)]
            L += [" 5 files changed, 10 insertions(+), 5 deletions(-)", ""]
        raw = "\n".join(L[:-1]) + "\n"
        res = self.run_c(raw, "git log --stat", 0, level="safe")
        self.assertTrue(res.applied, res.reason)
        out = res.text.split("\n")
        for l in raw.split("\n"):
            if "|" in l:
                self.assertIn(l, out)
        self.assertNotIn("body line 5 of", res.text)

    def test_missing_fact_falls_back_to_safe(self):
        raw, command = git_log_output(20), "git log -20"
        with mock.patch.dict(digest._DIGESTS, {"git_log": (
                lambda c: "nothing useful", digest._DIGESTS["git_log"][1], "git log")}):
            res = self._digest(raw, command, 0)
        self.assertFalse(res.kind.startswith("digest:"))
        self.assertEqual(res.text, self.run_c(raw, command, 0, level="safe").text)

    def test_secret_is_never_digested(self):
        raw = ls_output().replace("module_05.rs", "AKIAIOSFODNN7EXAMPLE")
        res = self._digest(raw, "ls -la src", 0)
        self.assertFalse(res.applied)
        self.assertEqual(self.stored(), [])

    def test_no_persist_keeps_raw(self):
        res = self._digest(ls_output(), "ls -la src", 0, persist=False)
        self.assertFalse(res.applied)
        self.assertEqual(self.stored(), [])

    def test_header_is_a_marker(self):
        res = self._digest(ls_output(), "ls -la src", 0)
        first = res.text.split("\n")[0]
        self.assertTrue(re.match(r"^\[tokenme: \d+ lines digested as ls -l;", first))
        from tokenme.compress import gates
        self.assertTrue(gates.is_marker_line(first))

    def test_cli_level_flag(self):
        from _support import run_cli
        proc = run_cli(["compress", "--command", "ls -la src", "--level", "digest"],
                       os.path.join(self.home, "cli"), stdin=ls_output())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(b"lines digested as ls -l", proc.stdout)


def _ctx(raw, command, code):
    from tokenme.compress.dispatch import parse_command
    from tokenme.compress.patterns import norm_line
    from tokenme.compress.result import Ctx
    body = raw[:-1] if raw.endswith("\n") else raw
    raw_lines = body.split("\n")
    return Ctx(raw, raw_lines, [norm_line(l) for l in raw_lines], raw.endswith("\n"),
               parse_command(command), code, code != 0, False, None)


if __name__ == "__main__":
    unittest.main()
