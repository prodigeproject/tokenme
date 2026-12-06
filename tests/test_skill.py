"""The skill can activate (TM-23, P1-7): a "Use when" description, linked
references with when-to-read rules, and lite/full/ultra through $ARGUMENTS.

Reads files only, so the tagged tests reach their assertions on the v0.1.0
tree (scripts/regression_proof.py).
"""
from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import ROOT, regression  # noqa: E402

SKILL_DIR = ROOT / "skills" / "tokenme"
REF_NAMES = ("layer1-prose.md", "layer2-code.md", "layer3-tools.md",
             "layer4-context.md")


def _skill():
    return (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")

class TestSkillActivation(unittest.TestCase):
    """TM-23: the skill can be found, its modes are real, its references linked."""

    def _frontmatter(self):
        text = _skill()
        m = re.match(r"^---\n(.*?)\n---\n", text.replace("\r\n", "\n"), re.S)
        self.assertIsNotNone(m)
        return m.group(1), text[m.end():]

    @regression("TM-23")
    def test_tm23_description_says_use_when(self):
        front, _ = self._frontmatter()
        desc = re.search(r"^description:(.*?)(?=^\S|\Z)", front, re.M | re.S).group(1)
        self.assertTrue(" ".join(desc.split()).startswith("Use when"), desc)
        self.assertNotIn("argument-hint", front)

    @regression("TM-23")
    def test_tm23_references_are_linked_with_when_to_read(self):
        _, body = self._frontmatter()
        for name in REF_NAMES:
            link = "[references/%s](references/%s)" % (name, name)
            self.assertIn(link, body)
            self.assertTrue((SKILL_DIR / "references" / name).is_file())
            line = next(ln for ln in body.splitlines() if link in ln)
            self.assertRegex(line, r"\): (before|when)")

    @regression("TM-23")
    def test_tm23_modes_read_arguments(self):
        _, body = self._frontmatter()
        self.assertIn("$ARGUMENTS", body)
        for mode in ("lite", "full", "ultra"):
            self.assertRegex(body, r"(?m)^- `%s`: " % mode)
        self.assertIn("means `full`", body)

if __name__ == "__main__":
    unittest.main()