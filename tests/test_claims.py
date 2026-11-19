"""Claims ledger and docs truthfulness (P0-7, TM-23, TM-24).

- every percentage and token total in the public docs carries an evidence
  anchor (scripts/claims_lint.py), with fixtures for the lint itself;
- the retracted headline only appears next to its CI, "in-sample" and
  "not significant";
- CLAIMS.md has all 23 audited rows with an allowed verdict and a source;
- the six-arm report keeps the TokenMe v2/v3 rows;
- grep checks for the retracted install line, argument-hint, the quality
  help text and the withdrawn CSV.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

from _support import ROOT, run_cli

FIXTURES = ROOT / "tests" / "fixtures" / "claims"
EVIDENCE = ROOT / "benchmark" / "evidence" / "claims_audit.json"
VERDICTS = ("reproduced", "restated", "withdrawn")


def _claims_lint():
    spec = importlib.util.spec_from_file_location(
        "claims_lint", str(ROOT / "scripts" / "claims_lint.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read(rel):
    with open(os.path.join(str(ROOT), rel), encoding="utf-8") as fh:
        return fh.read()


def _units(text):
    """Paragraphs outside fenced code; each table row is its own unit."""
    out, cur, fence = [], [], False
    for line in text.splitlines():
        if re.match(r"^\s{0,3}(```|~~~)", line):
            fence = not fence
            continue
        if fence:
            continue
        if not line.strip() or line.lstrip().startswith("|"):
            if cur:
                out.append("\n".join(cur))
            cur = []
            if line.strip():
                out.append(line)
            continue
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    return out


def _claims_rows():
    rows = []
    for line in _read("CLAIMS.md").splitlines():
        if re.match(r"^\| C\d{2} \|", line):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


class ClaimsLintTest(unittest.TestCase):
    def setUp(self):
        self.lint = _claims_lint()
        self.allow = str(ROOT / "docs" / "claims_allowlist.txt")

    def _run(self, *files):
        args = ["--root", str(FIXTURES), "--allowlist", self.allow]
        with contextlib.redirect_stdout(io.StringIO()):
            return self.lint.main(args + [str(FIXTURES / f) for f in files])

    def test_no_unanchored_numbers(self):
        # the real public docs: zero findings
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = self.lint.main(["--root", str(ROOT)])
        self.assertEqual(rc, 0, buf.getvalue())

    def test_default_scan_covers_public_docs(self):
        files = self.lint.default_files(str(ROOT))
        for rel in ("README.md", "BENCHMARK_RESULTS.md", "docs/measurement.md",
                    "docs/CHARTER.md",
                    "benchmark/audit_10_case/COMPACT_POLICY_REPORT.md",
                    "benchmark/audit_10_case/LATEST_6_ARM_REPORT.md",
                    "benchmark/audit_10_case/AUDIT_REPORT.md"):
            self.assertIn(rel, files)

    def test_fixture_unanchored_percentage_fails(self):
        self.assertEqual(self._run("unanchored.md"), 1)

    def test_fixture_allowlisted_constant_passes(self):
        self.assertEqual(self._run("allowlisted.md"), 0)

    def test_fixture_anchored_passes(self):
        self.assertEqual(self._run("anchored.md"), 0)

    def test_fixture_missing_key_fails(self):
        self.assertEqual(self._run("missing_key.md"), 1)

    def test_fixture_exploratory_needs_qualifier(self):
        self.assertEqual(self._run("unqualified.md"), 1)

    def test_fixture_table_uses_caption_anchor(self):
        self.assertEqual(self._run("table.md"), 0)

    def test_lint_reports_each_problem(self):
        linter = self.lint.Linter(str(FIXTURES), self.lint.load_allowlist(self.allow))
        found = linter.lint_text("x.md", "TokenMe saved 12% fewer tokens.\n\n"
                                         "Up to 10,000 characters.\n\n"
                                         "Bad <!-- evidence: e.json#x class=bogus --> 5%.\n")
        problems = [f["problem"] for f in found]
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("12%" in p for p in problems))
        self.assertTrue(any("unknown class" in p for p in problems))

    def _readme(self, body, begin=True, end=True, head="## Head-to-head (exploratory)"):
        linter = self.lint.Linter(str(FIXTURES), self.lint.load_allowlist(self.allow))
        parts = ["# Title", ""]
        if begin:
            parts += [self.lint.EXPLORATORY_BEGIN, ""]
        parts += [head, "", body, ""]
        if end:
            parts += [self.lint.EXPLORATORY_END, ""]
        return [f["problem"] for f in linter.lint_text("README.md", "\n".join(parts))]

    EXPL = ("Exploratory: TokenMe saved 12% tokens.\n"
            "<!-- evidence: evidence.json#runs.demo class=exploratory -->")

    def test_readme_exploratory_section_allows_exploratory_cost(self):
        self.assertEqual(self._readme(self.EXPL), [])

    def test_readme_cost_outside_section_still_needs_confirmatory(self):
        problems = self._readme(self.EXPL, begin=False, end=False)
        self.assertTrue(any("confirmatory" in p for p in problems), problems)

    def test_readme_exploratory_section_rules(self):
        # unqualified text, a non-exploratory anchor, broken markers, bad heading
        self.assertTrue(self._readme(self.EXPL.replace("Exploratory: ", "")))
        offline = self.EXPL.replace("class=exploratory", "class=offline")
        self.assertTrue(any("class=exploratory" in p for p in self._readme(offline)))
        self.assertTrue(self._readme(self.EXPL, end=False))
        self.assertTrue(self._readme(self.EXPL, head="## Head-to-head"))
        self.assertTrue(self._readme(self.EXPL + "\n\n" + self.lint.EXPLORATORY_BEGIN))

    def test_cli_exit_codes(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "claims_lint.py"), "--root", str(FIXTURES),
             str(FIXTURES / "unanchored.md")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b"unanchored", proc.stdout)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "claims_lint.py"), "--allowlist",
             str(FIXTURES / "does-not-exist.txt")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(proc.returncode, 2)


class ClaimsContentTest(unittest.TestCase):
    SCANNED = ("README.md", "BENCHMARK_RESULTS.md", "CLAIMS.md", "CHANGELOG.md")

    def _scanned_texts(self):
        lint = _claims_lint()
        rels = set(lint.default_files(str(ROOT))) | set(self.SCANNED)
        return {rel: _read(rel) for rel in sorted(rels)}

    def test_headline_qualified(self):
        seen = 0
        for rel, text in self._scanned_texts().items():
            for unit in _units(text):
                if "15.81" not in unit:
                    continue
                seen += 1
                low = unit.lower()
                with self.subTest(doc=rel, text=unit[:80]):
                    self.assertIn("CI", unit)
                    self.assertIn("in-sample", low)
                    self.assertIn("not significant", low)
        self.assertGreater(seen, 0)

    def test_claims_complete(self):
        rows = _claims_rows()
        self.assertEqual([r[0] for r in rows], ["C%02d" % i for i in range(1, 24)])
        evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        for row in rows:
            cid, verdict, source = row[0], row[3], row[6]
            with self.subTest(claim=cid):
                self.assertEqual(len(row), 8, row)
                m = re.match(r"\*\*(\w+)\*\*", verdict)
                self.assertIsNotNone(m, verdict)
                self.assertIn(m.group(1), VERDICTS)
                self.assertEqual(m.group(1), evidence["claims"][cid]["status"])
                path = re.search(r"`([^`]+)`", source)
                self.assertIsNotNone(path, source)
                exists = (ROOT / path.group(1)).exists()
                self.assertTrue(exists or "owner-machine only" in source,
                                "%s: %s neither exists nor is marked" % (cid, source))
                self.assertTrue(row[7], "policy sha256 column is empty")

    def test_evidence_runs_match_claims(self):
        ev = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        arms = ev["runs"]["runs_v4_luna_2"]["arms"]
        self.assertEqual(arms["baseline"]["total"], 784541)
        self.assertEqual(arms["tokenme_v4"]["total"], 660517)
        self.assertEqual(ev["stats"]["headline"]["total_ci95_pct"], [-33.1, 0.4])
        six = ev["runs"]["runs_latest_six_v3"]["delta_total_pct_vs_baseline"]
        self.assertEqual((six["tokenme_v2"], six["tokenme_v3"]), (19.7, 13.64))
        luna = ev["runs"]["runs_luna"]["arms"]
        self.assertEqual((luna["baseline"]["total"], luna["tokenme"]["total"]),
                         (836810, 751435))

    def test_six_arm_rows_complete(self):
        text = _read("benchmark/audit_10_case/LATEST_6_ARM_REPORT.md")
        self.assertRegex(text, r"(?m)^\| TokenMe v2 \| \+19\.70% \|")
        self.assertRegex(text, r"(?m)^\| TokenMe v3 \| \+13\.64% \|")
        # cost interval on the aggregate scale, per-case interval labelled
        self.assertIn("[-$0.00546, +$0.01100]", text)
        self.assertIn("per-case mean delta", text)

    def test_audit_report_totals_corrected(self):
        text = _read("benchmark/audit_10_case/AUDIT_REPORT.md")
        self.assertRegex(text, r"\| Normal \| 10/10 \| 823,381 .*\| 836,810 \|")
        self.assertRegex(text, r"\| TokenMe \| 10/10 \| 739,038 .*\| 751,435 \|")

    def test_compact_report_names_real_script_and_hidden_arm(self):
        text = _read("benchmark/audit_10_case/COMPACT_POLICY_REPORT.md")
        for needle in ("run_v4.py", "tokenme_v4", "tokenme_v3_before", "+2.12%"):
            self.assertIn(needle, text)

    def test_readme_has_no_competitor_ranking(self):
        text = _read("README.md")
        self.assertIn("## Benchmark status: exploratory, in-sample", text)
        self.assertNotIn("Latest live benchmark", text)
        for row in ("| Caveman skill |", "| RTK treatment |", "1,195,620"):
            self.assertNotIn(row, text)
        self.assertIn("## What is implemented today", text)
        self.assertIn("## Not implemented", text)


class DocsGrepTest(unittest.TestCase):
    """Retracted doc strings stay gone (TM-23, TM-24)."""

    EXACT = re.compile(r"(?<!\.)tokenme" + r"\[exact\]")

    def _text_files(self):
        lint = _claims_lint()
        visible = lint._git_visible(str(ROOT))
        for dirpath, dirnames, filenames in os.walk(str(ROOT)):
            dirnames[:] = [d for d in dirnames if d not in (
                ".git", ".venv", "venv", "__pycache__", "_cleanroom", "fixtures",
                "tokenme.egg-info") and not d.startswith("runs")]
            for name in filenames:
                if not name.endswith((".md", ".toml", ".py", ".txt", ".cfg")):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, str(ROOT)).replace(os.sep, "/")
                if visible is not None and rel not in visible:
                    continue
                if rel == "TOKENME_V3_SHOWCASE_EN.md":
                    continue  # untracked owner draft; see CLAIMS.md checklist
                yield rel, path

    def test_tm24_no_pypi_install_line(self):
        hits = []
        for rel, path in self._text_files():
            with open(path, encoding="utf-8", errors="replace") as fh:
                for no, line in enumerate(fh, 1):
                    if self.EXACT.search(line):
                        hits.append("%s:%d" % (rel, no))
        self.assertEqual(hits, [])
        self.assertIn('pip install ".[exact]"', _read("README.md"))

    def test_tm23_skill_has_no_argument_hint(self):
        text = (ROOT / "skills" / "tokenme" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("argument-hint", text)

    def test_quality_help_says_experimental(self):
        with tempfile.TemporaryDirectory() as base:
            proc = run_cli(["quality", "--help"], base)
        self.assertEqual(proc.returncode, 0)
        out = " ".join(proc.stdout.decode("utf-8", "replace").split())
        self.assertIn("experimental", out.lower())
        self.assertIn("not a safety gate", out)

    def test_withdrawn_csv_moved(self):
        self.assertFalse((ROOT / "benchmark_results.csv").exists())
        legacy = ROOT / "benchmark" / "legacy" / "benchmark_results.csv"
        self.assertTrue(legacy.read_text(encoding="utf-8").startswith("# WITHDRAWN"))


if __name__ == "__main__":
    unittest.main()
