"""A/A pilot planner and sizing (P2-7), with the MOCK agent only.

No pilot has been run: these tests drive the planner, the measurement code
and `power.py --from-pilot` on mock result roots (a dry run of the harness;
the mock's numbers say nothing about any host).
"""
from __future__ import annotations

import json
import pathlib
import statistics
import sys
import tempfile
import unittest

from ._benchsupport import BENCH, ROOT, call, sandboxed

sys.path.insert(0, str(BENCH / "pilot"))
sys.path.insert(0, str(BENCH / "tasks"))

import pilot  # noqa: E402
import power  # noqa: E402
import runner  # noqa: E402

try:
    import tomllib  # noqa: F401
    HAVE_TOML = True
except ImportError:          # pragma: no cover
    HAVE_TOML = False


class PlannerTest(unittest.TestCase):

    def test_pick_tasks_is_seeded_and_stratified(self):
        pack = json.loads((ROOT / pilot.DEV_PACK).read_text(encoding="utf-8"))
        a, b = pilot.pick_tasks(pack), pilot.pick_tasks(pack)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 20)
        strata = {t["id"]: t["stratum"] for t in pack["tasks"]}
        self.assertEqual({strata[i] for i in a}, set(strata.values()))
        self.assertNotEqual(a, pilot.pick_tasks(pack, seed=1))

    def test_subset_pack_validates(self):
        import packlib
        pack = json.loads((ROOT / pilot.DEV_PACK).read_text(encoding="utf-8"))
        sub = pilot.subset_pack(pack, pilot.pick_tasks(pack))
        self.assertEqual(packlib.validate(sub), [])
        self.assertTrue(sub["contaminated"])

    def test_beta_concentration_inverts_beta_binomial_variance(self):
        k, m, c = 6, 0.7, 2.0
        var = m * (1 - m) * (k + c) / (k * (c + 1))
        # two-point sample with that mean and population variance
        d = var ** 0.5
        got, note = pilot.beta_concentration([m - d, m + d], k)
        self.assertAlmostEqual(got, c, places=9)
        self.assertEqual(note, "method of moments")
        self.assertIsNone(pilot.beta_concentration([0.7, 0.7, 0.7], k)[0])
        self.assertEqual(pilot.beta_concentration([0.0, 1.0], k)[0], 0.01)


@unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
class PilotDryRunTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def mock_pilot(self, host, model, *extra):
        rc, out, err = call(pilot.main, ["design", "--host", host, "--model", model,
                                         "--out", str(self.tmp / "d")])
        self.assertEqual(rc, 0, err)
        design = self.tmp / "d" / ("pilot-%s.design.json" % host)
        d = json.loads(design.read_text(encoding="utf-8"))
        self.assertEqual(d["arms"], ["normal", "normal_b"])
        self.assertEqual(d["design"]["k"], 3)
        root = self.tmp / host
        rc, out, err = call(runner.main, ["--design", str(design), "--result-root", str(root),
                                          "--quiet", "--mock-log-sd", "0.23"] + list(extra))
        self.assertEqual(rc, 0, err)
        return root

    def test_pilot_report_fields_and_sizing(self):
        cc = self.mock_pilot("claude-code", "claude-sonnet-4-6")
        cx = self.mock_pilot("codex", "gpt-5.6-luna")
        out = self.tmp / "p"
        rc, so, err = call(pilot.main, ["measure", str(cc), str(cx), "--out", str(out),
                                        "--bootstrap-b", "1000"])
        self.assertEqual(rc, 0, so + err)
        doc = json.loads((out / "pilot.json").read_text(encoding="utf-8"))
        self.assertTrue(doc["mock"])
        for host in ("claude-code", "codex"):
            h = doc["hosts"][host]
            for field in pilot.FIELDS:
                self.assertIn(field, h)
            self.assertEqual((h["cells"], h["tasks"], h["k"]), (120, 20, 3))
            self.assertTrue(h["ledger_verified"])
            self.assertTrue(h["valid"], h["validity_reasons"])
            self.assertIn("MOCK", h["label"])
        md = (out / "PILOT_AA.md").read_text(encoding="utf-8")
        self.assertIn("MOCK DRY RUN", md)
        for label in ("cost per session", "per-cell log SD", "Beta concentration",
                      "error rate", "wall time"):
            self.assertIn(label, md)
        # bench/ledger.py verify exits 0 on each pilot root
        import ledger
        for root in (cc, cx):
            self.assertEqual(call(ledger.main, ["verify", str(root)])[0], 0)
        # --from-pilot: byte-identical output for the same inputs
        outs = []
        for name in ("s1.json", "s2.json"):
            rc, _, err = call(power.main, ["--from-pilot", str(out / "pilot.json"), "--out",
                                           str(self.tmp / name), "--sims", "200"])
            self.assertEqual(rc, 0, err)
            outs.append((self.tmp / name).read_bytes())
        self.assertEqual(outs[0], outs[1])
        sizing = json.loads(outs[0])
        self.assertTrue(sizing["pilot_mock"])
        for host in ("claude-code", "codex"):
            ch = sizing["hosts"][host]["chosen"]
            self.assertIn(ch["k"], (3, 4, 5))
            self.assertIn(ch["n"], (48, 60))
        self.assertTrue(sizing["budget"]["fits"])

    def test_aa_validity_gate_fails_on_a_biased_arm(self):
        cc = self.mock_pilot("claude-code", "claude-sonnet-4-6", "--mock-arm-ratio",
                             "normal_b=1.6")
        m = pilot.measure_root(str(cc), B=1000)
        self.assertFalse(m["valid"])
        self.assertTrue(any("must contain 1.00" in r for r in m["validity_reasons"]))


class BudgetProjectionTest(unittest.TestCase):

    def charter(self, total, cc, cx):
        doc = json.loads((BENCH / "charter.json").read_text(encoding="utf-8"))
        doc["budget"].update(budget_usd_cap=total,
                             per_host_caps_usd={"claude-code": cc, "codex": cx})
        return doc

    def pilot(self, usd):
        return {"claude-code": {"cost_per_session_usd": usd},
                "codex": {"cost_per_session_usd": usd}}

    def test_fits_without_cuts(self):
        p = power.project_budget(self.pilot(0.05), power.DEFAULT_PLAN,
                                 {"claude-code": (48, 3), "codex": (48, 3)},
                                 self.charter(1500, 800, 600))
        self.assertTrue(p["fits"])
        self.assertEqual(p["cuts_applied"], [])
        cc_cells = 48 * 3 * 6 + 24 * 3 * 2 + 10 * 3 * 8
        self.assertEqual(p["cells"]["claude-code"], cc_cells)
        self.assertAlmostEqual(p["usd"]["claude-code"], round(cc_cells * 0.05 * 1.3, 2))

    def test_cut_order_is_applied_in_order(self):
        ch = self.charter(1500, 800, 600)
        p = power.project_budget(self.pilot(0.45), power.DEFAULT_PLAN,
                                 {"claude-code": (48, 5), "codex": (48, 5)}, ch)
        self.assertTrue(p["fits"], p)
        self.assertEqual(p["cuts_applied"], ch["cut_order"][:len(p["cuts_applied"])])
        self.assertGreaterEqual(len(p["cuts_applied"]), 3)
        self.assertEqual(sorted(p["sizes"]), ["claude-code"])     # cut 3: one host
        stop = power.project_budget(self.pilot(50.0), power.DEFAULT_PLAN,
                                    {"claude-code": (60, 5), "codex": (60, 5)}, ch)
        self.assertFalse(stop["fits"])
        self.assertTrue(stop.get("stop"))
        self.assertEqual(stop["cuts_applied"][-1], ch["cut_order"][-1])

    def test_underpowered_ni_is_declared(self):
        pil = {"hosts": {"codex": {"cost_per_session_usd": 0.01, "log_sd": 0.23,
                                   "beta_concentration": 1000.0, "mean_solve": 0.5}}}
        doc = power.from_pilot(pil, None, sims=200)
        self.assertTrue(doc["hosts"]["codex"]["underpowered_ni"])
        self.assertIn("cannot enable any default", doc["prereg_statement"])


if __name__ == "__main__":
    unittest.main()
