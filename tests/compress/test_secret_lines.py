"""Gate 3 per line: a secret-shaped string is shown, never elided, never stored.

Before, any secret-shaped span refused the whole output. Now:

* every secret-shaped string in raw must appear in the output (else raw);
* the lines that hold one are never elided by a safe kind or a digest;
* the recall store only ever receives raw with those lines replaced by a
  placeholder, so `tokenme recall` restores every elided line byte-exact and
  never returns the secret;
* a private-key block, or secret lines on more than a quarter of the output,
  still refuses the whole output, and TOKENME_SECRET_GATE=whole restores the
  old whole-output refusal.
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from ._compsupport import HomeMixin, diff_output

from tokenme import compress as tc  # noqa: E402
from tokenme.compress import gates, recall  # noqa: E402
from tokenme import redact  # noqa: E402

# Fake keys, built at runtime so the literal never sits in the source
# (GitHub push protection scans for it).
AWS = "AKIA" + "Q3EGTRZ7XK2PLM4N"
LIVE = "sk_" + "live_" + "ABCDEFGH12345678abcdefgh"


def _grep(n=120, secret_at=90):
    rows = ["src/m%d.py:%d:    token_count = compute(%d)" % (i % 7, i, i) for i in range(n)]
    rows[secret_at] = "src/m6.py:%d:    api_key = '%s'" % (secret_at, LIVE)
    return "\n".join(rows) + "\n"


def _pytest(n=200, secret_at=50):
    rows = ["tests/test_api.py::test_%d PASSED [ %d%%]" % (i, i // 2) for i in range(n)]
    rows = ["======== test session starts ========"] + rows + ["======== %d passed in 1.00s ========" % n]
    rows.insert(secret_at, "DEBUG aws_access_key_id = " + AWS)
    return "\n".join(rows) + "\n"


class SecretLinesTest(HomeMixin, unittest.TestCase):

    def _blobs(self):
        return b"".join(p.read_bytes() for p in Path(self.home, "recall").rglob("*.bin"))

    def _check(self, raw, command, secret, level=None):
        res = self.run_c(raw, command, 0, level=level) if level else self.run_c(raw, command, 0)
        self.assertTrue(res.applied, res.reason)
        self.assertIn(secret, res.text)
        self.assertNotIn(secret.encode(), self._blobs())
        if res.recall_id:
            restored = recall.read(res.recall_id, home=self.home)
            self.assertNotIn(secret.encode(), restored)
            # every line other than the secret one comes back byte-exact
            raw_lines = raw.split("\n")
            got = restored.decode("utf-8").split("\n")
            self.assertEqual(len(got), len(raw_lines))
            for a, b in zip(raw_lines, got):
                if secret in a:
                    self.assertIn("holds a secret-shaped string", b)
                else:
                    self.assertEqual(a, b)
        return res

    def test_grep_digest_shows_a_secret_match_past_the_per_file_cap(self):
        self._check(_grep(), "rg -n token", LIVE)

    def test_grep_safe_keeps_a_secret_match_past_the_cap(self):
        res = self._check(_grep(), "rg -n token", LIVE, level="safe")
        self.assertIn("90:    api_key = '%s'" % LIVE, res.text.split("\n"))

    def test_pytest_keeps_the_secret_line(self):
        for level in ("safe", "digest"):
            with self.subTest(level=level):
                self._check(_pytest(), "pytest -v -s", AWS, level=level)

    def test_diff_never_elides_a_secret_context_line(self):
        raw = diff_output()
        lines = raw.split("\n")
        ctx = [i for i, l in enumerate(lines) if l.startswith(" ") and len(l) > 4]
        k = ctx[len(ctx) // 2]
        lines[k] = " " + "aws_key = " + AWS
        raw = "\n".join(lines)
        res = self.run_c(raw, "git diff -U50", 0, level="safe")
        if res.applied:
            self.assertIn(" aws_key = " + AWS, res.text.split("\n"))
            self.assertNotIn(AWS.encode(), self._blobs())
        else:
            self.assertEqual(res.text, raw)

    def test_secret_not_shown_falls_back(self):
        raw = _pytest()
        prot = gates.secret_protection(raw, raw[:-1].split("\n"))
        self.assertTrue(prot.lines)
        self.assertFalse(prot.shown_in("nothing here"))
        self.assertTrue(prot.shown_in("x " + AWS + " y"))

    def test_private_key_block_refuses_the_whole_output(self):
        raw = _pytest().replace("DEBUG aws_access_key_id = " + AWS, "-----BEGIN RSA PRIVATE KEY-----")
        res = self.run_c(raw, "pytest -v -s", 0)
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "secret")
        self.assertEqual(self.stored(), [])

    def test_many_secret_lines_refuse_the_whole_output(self):
        rows = ["k%d: api_key = 'sk_live_%024d'" % (i, i) for i in range(40)]
        rows += ["tests/test_a.py::test_%d PASSED" % i for i in range(60)]
        raw = "\n".join(rows) + "\n"
        self.assertIs(gates.secret_protection(raw, raw[:-1].split("\n")), False)

    def test_whole_switch_restores_the_old_refusal(self):
        with mock.patch.dict(os.environ, {"TOKENME_SECRET_GATE": "whole"}):
            res = self.run_c(_grep(), "rg -n token", 0)
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "secret")
        self.assertEqual(self.stored(), [])

    def _scans(self, raw, command):
        with mock.patch.object(redact, "find", side_effect=redact.find) as find:
            res = self.run_c(raw, command, 0, level="digest")
        self.assertTrue(res.applied, res.reason)
        self.assertTrue(res.recall_id)      # the store ran too
        return find.call_count

    def test_one_secret_scan_per_text(self):
        # The scan is the slowest gate: the digest level, the safe level and
        # the recall store must share it, or a large diff misses the hook's
        # deadline. With a secret the masked text needs a scan of its own.
        self.assertEqual(self._scans(_grep().replace(LIVE, "x"), "rg -n token"), 1)
        self.assertEqual(self._scans(_grep(), "rg -n token"), 2)

    def test_store_skips_the_scan_only_for_the_exact_clean_text(self):
        bad = "key %s here" % AWS
        for clean in (None, "", "key here", bad + "\n"):
            self.assertEqual(recall.store(bad.encode(), self.home, clean_text=clean),
                             (None, "secret"), clean)
        self.assertEqual(self.stored(), [])

    def test_no_secret_means_no_protection(self):
        raw = _grep().replace(LIVE, "x")
        self.assertIsNone(gates.secret_protection(raw, raw[:-1].split("\n")))


if __name__ == "__main__":
    unittest.main()
