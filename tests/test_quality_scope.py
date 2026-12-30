"""P3-8: the quality guard's scope is the one docs/DECISIONS.md allows.

- No added-weakening rules unless the P2-8 outcome line records outcome C
  (comparators reach under 80% recall on added weakenings).
- The guard stays advisory: no hook imports it, so it never blocks or
  continues a session, and the docs and help say "advisory"/"experimental".
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import re
import sys
import unittest

from _support import ROOT

sys.path.insert(0, str(ROOT))

from tokenme import quality_rules  # noqa: E402

OUTCOME_RE = re.compile(r"^P2-8 outcome \(decide\.py\): (?P<o>.+?)\s*$", re.M)


def recorded_outcome() -> str:
    text = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    m = OUTCOME_RE.search(text)
    return m.group("o") if m else ""


class TestQualityScope(unittest.TestCase):

    def test_no_added_weakening_rules_without_outcome_c(self):
        added = [r["rule_id"] for r in quality_rules.RULES
                 if r["direction"] == "added" or r["rule_id"].startswith("added.")]
        if "weakening=C" in recorded_outcome():
            return
        self.assertEqual(added, [], "added-weakening rules need P2-8 outcome C "
                                    "in docs/DECISIONS.md (recorded: %r)" % recorded_outcome())

    def test_outcome_line_is_present(self):
        self.assertTrue(recorded_outcome())

    def test_no_hook_imports_the_guard(self):
        for p in list((ROOT / "tokenme" / "hooks").glob("*.py")) + list((ROOT / "hooks").glob("*.py")):
            src = p.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"\bquality(_ast|_rules)?\b.*import|import .*\bquality\b",
                                str(p))

    def test_runtime_never_imports_bench(self):
        for name in ("quality.py", "quality_ast.py", "quality_rules.py"):
            src = (ROOT / "tokenme" / name).read_text(encoding="utf-8")
            self.assertNotIn("bench", re.findall(r"^\s*(?:from|import)\s+(\S+)", src, re.M))

    def test_docs_say_advisory(self):
        doc = (ROOT / "docs" / "quality-guard.md").read_text(encoding="utf-8")
        self.assertIn("advisory", doc.lower())
        self.assertIn("--fail-on", doc)
        self.assertIn("tokenme.quality/2", doc)


if __name__ == "__main__":
    unittest.main()
