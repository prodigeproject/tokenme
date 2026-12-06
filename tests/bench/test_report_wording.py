"""Analysis families and report wording (P2-5): bench/analyze.py and bench/report.py."""
from __future__ import annotations

import json
import pathlib
import re
import tempfile
import unittest

from ._benchsupport import call, design, pack, sandboxed, write_json

import analyze  # noqa: E402
import ledger  # noqa: E402
import report  # noqa: E402
import runner  # noqa: E402

FORBIDDEN = re.compile(r"reduced|saves|cheaper", re.I)


def _row(arm, ratio, lo, hi, holm_p, ni=True, mde=0.085):
    return {"arm": arm, "vs": "normal", "n_tasks": 48, "ratio": ratio, "lo": lo, "hi": hi,
            "holm_p": holm_p, "wilcoxon_p": holm_p, "mde_holm": mde,
            "ni": {"diff_pp": 0.0, "lb95_pp": -3.0 if ni else -9.0, "margin_pp": 7.5,
                   "holds": ni}, "harm_alarm": [], "strata": {}}


def _report(rows, mode="CONFIRMATORY", agent="real", runs=("run-1",), prereg="ab" * 32,
            arms=("normal", "normal_b", "tm_c2")):
    fam = {"normal": "control", "normal_b": "aa"}
    return {
        "schema": 1, "run_id": "run-1", "runs": list(runs), "mode": mode, "agent": agent,
        "host": "claude-code", "model": "m", "prereg_sha256": prereg,
        "prereg_arms": list(arms), "run_status": "complete", "k": 3, "aa_valid": True,
        "arms": [{"id": a, "family": fam.get(a, "decision")} for a in arms],
        "cells_planned": 432, "cells_with_terminal_attempt": 432, "attempts": 433,
        "realized_mde_holm": 0.085,
        "itt": {"totals": [{"arm": a, "cells": 144, "cost_usd": 7.2, "solve_rate": 0.8,
                            "fresh_input_tokens": 1000, "cached_input_tokens": 9000,
                            "output_tokens": 500, "requests": 300, "tool_calls": 900,
                            "cost_per_solved": {"value": 0.0625, "lo": 0.05, "hi": 0.07}}
                           for a in arms],
                "families": {"decision": rows, "attribution": [], "descriptive": []},
                "aa": [dict(_row("normal_b", 1.01, 0.95, 1.07, None), valid=True)]},
    }


class WordingTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def gen(self, rep, *extra):
        path = write_json(self.tmp / "report.json", rep)
        out = self.tmp / "REPORT.md"
        rc, o, err = call(report.main, [str(path), "--out", str(out)] + list(extra))
        return rc, (out.read_text(encoding="utf-8") if out.exists() else ""), err

    def test_wording(self):
        """CI [0.88, 1.02]: 'no detectable difference', never reduced/saves/cheaper."""
        rc, md, err = self.gen(_report([_row("tm_c2", 0.95, 0.88, 1.02, 0.21)]))
        self.assertEqual(rc, 0, err)
        self.assertIn("no detectable difference", md)
        self.assertIn("MDE 8.5%", md)
        self.assertIsNone(FORBIDDEN.search(md), FORBIDDEN.search(md))
        for needle in ("normal_b", "A/A valid", "cached input", "fresh input", "requests",
                       "tool calls", "Realized cost MDE"):
            self.assertIn(needle, md)

    def test_missing_prereg_arm_exits_2(self):
        rep = _report([_row("tm_c2", 0.95, 0.88, 1.02, 0.21)])
        rep["prereg_arms"].append("tm_c3")
        rc, md, err = self.gen(rep)
        self.assertEqual(rc, 2)
        self.assertIn("tm_c3", err)
        prereg = write_json(self.tmp / "prereg.json", {"arms": [{"id": "normal"},
                                                                {"id": "ghost"}]})
        rc, md, err = self.gen(_report([_row("tm_c2", 0.95, 0.88, 1.02, 0.21)]),
                               "--prereg", str(prereg))
        self.assertEqual(rc, 2)

    def test_claim_needs_ci_holm_and_ni(self):
        cases = [
            (_row("tm_c2", 0.85, 0.80, 0.95, 0.01), True),          # all three hold
            (_row("tm_c2", 0.85, 0.80, 0.95, 0.01, ni=False), False),
            (_row("tm_c2", 0.85, 0.80, 0.95, 0.08), False),          # Holm p too high
            (_row("tm_c2", 0.97, 0.90, 1.01, 0.01), False),          # CI includes 1
        ]
        for row, claim in cases:
            with self.subTest(row=row):
                rc, md, err = self.gen(_report([row]))
                self.assertEqual(rc, 0, err)
                self.assertEqual(bool(FORBIDDEN.search(md)), claim, md)
        self.assertIn("higher cost", report.verdict(_row("x", 1.2, 1.1, 1.3, 0.01)))

    def test_readme_refusals(self):
        row = [_row("tm_c2", 0.95, 0.88, 1.02, 0.21)]
        snippet = str(self.tmp / "snippet.md")
        for rep, why in ((_report(row, mode="EXPLORATORY"), "CONFIRMATORY"),
                         (_report(row, agent="mock"), "mock"),
                         (_report(row, runs=("a", "b")), "one run"),
                         (_report(row, prereg=None), "pre-registered")):
            with self.subTest(why=why):
                rc, md, err = self.gen(rep, "--readme", snippet)
                self.assertEqual(rc, 2)
                self.assertIn(why, err)
        rc, md, err = self.gen(_report(row), "--readme", snippet)
        self.assertEqual(rc, 0, err)
        self.assertIn("no detectable difference", pathlib.Path(snippet).read_text("utf-8"))


class AnalyzeTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.pack = write_json(self.tmp / "pack.json", pack(12))

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def mock_run(self, arms, name, *extra):
        d = write_json(self.tmp / ("%s.json" % name),
                       design(self.pack, arms=arms, k=3, seed=11, run_id=name))
        rc, out, err = call(runner.main, ["--design", str(d), "--result-root",
                                          str(self.tmp / name), "--quiet",
                                          "--mock-log-sd", "0.23"] + list(extra))
        self.assertEqual(rc, 0, err)
        return analyze.analyze(str(self.tmp / name), B=1000)

    ARMS = [{"id": "normal", "family": "control"}, {"id": "normal_b", "family": "aa"},
            {"id": "tm_c1", "family": "decision"}, {"id": "tm_c2", "family": "decision"}]
    COMP = [{"id": "caveman", "family": "descriptive"},
            {"id": "tm_hint_v01", "family": "descriptive"}]

    def test_family_separation(self):
        """Adding descriptive arms leaves the decision family's Holm p-values byte-identical."""
        with_comp = self.mock_run(self.ARMS + self.COMP, "with",
                                  "--mock-arm-ratio", "tm_c2=0.85")
        without = self.mock_run(self.ARMS, "without", "--mock-arm-ratio", "tm_c2=0.85")
        dec_a = with_comp["itt"]["families"]["decision"]
        dec_b = without["itt"]["families"]["decision"]
        self.assertEqual(json.dumps(dec_a, sort_keys=True), json.dumps(dec_b, sort_keys=True))
        self.assertEqual([r["arm"] for r in with_comp["itt"]["families"]["descriptive"]],
                         ["caveman", "tm_hint_v01"])
        self.assertEqual(without["itt"]["families"]["descriptive"], [])
        holm = [r["holm_p"] for r in dec_a]
        self.assertTrue(all(h is not None for h in holm))

    def test_cost_per_solved(self):
        """Cost per solved task is a ratio of sums; analyze refuses Wilcoxon on it."""
        rep = self.mock_run(self.ARMS, "cps")
        attempts = ledger.read_records(self.tmp / "cps" / ledger.ATTEMPTS)
        cells = analyze.cell_table(attempts)
        for t in rep["itt"]["totals"]:
            mine = [c for c in cells if c["arm"] == t["arm"]]
            want = sum(c["cost"] for c in mine) / sum(1 for c in mine if c["solved"])
            self.assertAlmostEqual(t["cost_per_solved"]["value"], want, places=12)
            self.assertEqual(t["cost_per_solved"]["method"], "ratio of sums")
            self.assertIsNone(t["cost_per_solved"]["test"])
            self.assertLessEqual(t["cost_per_solved"]["lo"], t["cost_per_solved"]["value"])
        with self.assertRaises(analyze.AnalysisError):
            analyze.paired_test("cost_per_solved", [0.1, -0.2, 0.3])

    def test_end_to_end_mock_run(self):
        rep = self.mock_run(self.ARMS, "e2e", "--mock-arm-ratio", "tm_c2=0.7")
        self.assertEqual(rep["mode"], "EXPLORATORY")
        self.assertEqual(rep["cells_planned"], 12 * 4 * 3)
        self.assertEqual(rep["terminal_share"], 1.0)
        self.assertTrue(rep["aa_valid"])
        rows = {r["arm"]: r for r in rep["itt"]["families"]["decision"]}
        self.assertLess(rows["tm_c2"]["hi"], 1.0)
        self.assertLess(rows["tm_c2"]["holm_p"], 0.05)
        self.assertGreater(rows["tm_c1"]["hi"], 1.0)
        self.assertIn("per_protocol", rep)
        out = self.tmp / "e2e" / "report.json"
        rc, o, err = call(analyze.main, [str(self.tmp / "e2e"), "--B", "500"])
        self.assertEqual(rc, 0, err)
        rc, o, err = call(report.main, [str(out)])
        self.assertEqual(rc, 0, err)
        rc, o, err = call(report.main, [str(out), "--readme", str(self.tmp / "s.md")])
        self.assertEqual(rc, 2)                         # exploratory + mock
        md = (self.tmp / "e2e" / "REPORT.md").read_text(encoding="utf-8")
        self.assertIn("EXPLORATORY", md)

    def test_broken_ledger_refused(self):
        self.mock_run(self.ARMS, "broken")
        p = self.tmp / "broken" / ledger.ATTEMPTS
        lines = p.read_bytes().split(b"\n")
        lines[3] = lines[3].replace(b'"attempt":1', b'"attempt":2')
        p.write_bytes(b"\n".join(lines))
        with self.assertRaises(analyze.AnalysisError):
            analyze.analyze(str(self.tmp / "broken"), B=200)


if __name__ == "__main__":
    unittest.main()
