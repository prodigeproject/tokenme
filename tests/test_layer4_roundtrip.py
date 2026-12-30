"""P3-1: layer4 checkpoint round trip (TM-08) and config_audit noise (TM-27).

parse_checkpoint(generate_checkpoint(x)) == x on every field for 500 seeded
checkpoints: unicode, en dashes, bullets and colons inside values, empty
lists and commas in file names. Values are one stripped line each, which is
what generate_checkpoint writes.
"""
from __future__ import annotations

import hashlib
import pathlib
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _support import regression  # noqa: E402
from tokenme import layer4  # noqa: E402

# short words only: nothing here is long or random enough to look like a
# secret to tokenme.redact, which generate_checkpoint applies first
WORDS = ["build", "auth", "caf\u00e9", "\u65e5\u672c", "na\u00efve", "\u2013", "-", "*", "a,b",
         "x, y", "data,v2.csv", "src/a.py", "C:\\tmp\\f.txt", "key: value", "Goal:", "- Done:",
         "(none)", "[tokenme: 3 lines elided]", "\u00fcber", "\u0436\u0443\u043a", "50%",
         "#1", "'q'", '"dq"', "a\tb", "CHECKPOINT", "\U0001F600", "emoji\u200dzwj"]


def _value(rng):
    return " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 4))).strip()


def _items(rng):
    # an item that is exactly "(none)" is the empty-list marker by spec
    # (P3-1), so it is outside the round-trip domain; "(none) x" is inside
    items = [_value(rng) for _ in range(rng.choice((0, 0, 1, 2, 3, 5)))]
    return [i if i != "(none)" else "(none) x" for i in items]


def _case(rng):
    return {"goal": _value(rng), "done": _items(rng), "files": _items(rng),
            "decisions": _items(rng), "next_step": _value(rng)}


class TestCheckpointRoundTrip(unittest.TestCase):

    @regression("TM-08")
    def test_tm08_seeded_roundtrip_500(self):
        rng = random.Random(20261107)
        for i in range(500):
            x = _case(rng)
            with self.subTest(i=i):
                self.assertEqual(layer4.parse_checkpoint(layer4.generate_checkpoint(**x)), x)

    @regression("TM-08")
    def test_tm08_commas_in_file_names_and_empty_lists(self):
        x = {"goal": "g", "done": ["a"], "files": ["data,v2.csv", "b.py"], "decisions": [],
             "next_step": "n"}
        self.assertEqual(layer4.parse_checkpoint(layer4.generate_checkpoint(**x)), x)
        empty = {"goal": "g", "done": [], "files": [], "decisions": [], "next_step": "n"}
        self.assertEqual(layer4.parse_checkpoint(layer4.generate_checkpoint(**empty)), empty)

    def test_plain_files_stay_a_comma_list(self):
        block = layer4.generate_checkpoint("g", [], ["a.py", "b.py"], [], "n")
        self.assertIn("- Open files: a.py, b.py", block)

    def test_line_breaks_are_folded(self):
        block = layer4.generate_checkpoint("two\nlines", ["x\r\ny"], [], [], "n")
        parsed = layer4.parse_checkpoint(block)
        self.assertEqual((parsed["goal"], parsed["done"]), ("two lines", ["x y"]))

    def test_older_blocks_still_parse(self):
        old = ("CHECKPOINT\n- Goal: g\n- Done:\n  - (none)\n- Open files: a.py, b.py\n"
               "- Decisions:\n  - use utf-8\n- Next step: n")
        self.assertEqual(layer4.parse_checkpoint(old),
                         {"goal": "g", "done": [], "files": ["a.py", "b.py"],
                          "decisions": ["use utf-8"], "next_step": "n"})
        self.assertEqual(layer4.parse_checkpoint(old.replace("a.py, b.py", "(none)"))["files"], [])


class TestConfigAudit(unittest.TestCase):

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-audit-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.md = self.dir / "CLAUDE.md"
        self.md.write_text(
            "# Rules\n- Never commit secrets.\n- Never force-push to main.\n"
            "- Never skip the test suite before a release.\n- Do not edit generated files.\n"
            "- Do not add dependencies without asking.\n- Do not log tokens or passwords.\n",
            encoding="utf-8")

    @regression("TM-27")
    def test_tm27_same_path_twice_is_not_a_duplicate(self):
        res = layer4.config_audit([str(self.md), str(self.md),
                                   str(self.dir / "." / "CLAUDE.md")])
        self.assertEqual([f for f in res["findings"] if f["issue"] == "duplicate_content"], [])
        self.assertEqual(res["files_scanned"], 1)

    @regression("TM-27")
    def test_tm27_six_rule_file_is_clean(self):
        res = layer4.config_audit([str(self.md)])
        self.assertEqual([f for f in res["findings"] if f["issue"] == "repeated_instruction"], [])

    def test_a_repeated_rule_line_is_flagged(self):
        self.md.write_text("- Never commit secrets.\n* never commit   secrets\n", encoding="utf-8")
        res = layer4.config_audit([str(self.md)])
        self.assertEqual([f["issue"] for f in res["findings"]], ["repeated_instruction"])

    def test_two_files_with_shared_content_are_duplicates(self):
        other = self.dir / "AGENTS.md"
        other.write_text(self.md.read_text(encoding="utf-8"), encoding="utf-8")
        res = layer4.config_audit([str(self.md), str(other)])
        self.assertEqual([f["issue"] for f in res["findings"]], ["duplicate_content"])

    def test_md5_is_not_used_for_security(self):
        calls = []
        real = hashlib.md5

        def fips_md5(data=b"", **kw):
            calls.append(kw)
            if not kw.get("usedforsecurity", True) is False:
                raise ValueError("md5 disabled for FIPS")
            return real(data)
        with mock.patch.object(layer4.hashlib, "md5", fips_md5):
            fps = layer4._fingerprint("a line that is long enough to fingerprint")
        self.assertTrue(fps)
        self.assertEqual(calls[0], {"usedforsecurity": False})

    def test_md5_fallback_without_usedforsecurity(self):
        real = hashlib.md5

        def py38_md5(data=b"", **kw):
            if kw:
                raise TypeError("unexpected keyword argument 'usedforsecurity'")
            return real(data)
        with mock.patch.object(layer4.hashlib, "md5", py38_md5):
            self.assertEqual(layer4._md5(b"abc"), real(b"abc").hexdigest())


if __name__ == "__main__":
    unittest.main()
