"""Power and MDE simulation (P2-5): bench/power.py reproduces the plan's reference table."""
from __future__ import annotations

import unittest

from ._benchsupport import call

import power  # noqa: E402

# plan section 7: NI power at true difference 0, n=48, margin 7.5 pp
REFERENCE_NI = {"k3_c4": 0.56, "k3_c1": 0.75, "k5_c4": 0.76, "k5_c1": 0.89}


class PowerTableTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.table = power.reference_table()

    def test_power_table(self):
        for key, want in REFERENCE_NI.items():
            with self.subTest(cell=key):
                self.assertAlmostEqual(self.table["ni_power"][key], want, delta=0.04)
        self.assertAlmostEqual(self.table["cost_mde"]["n48_k3_a0.05"], 0.074, delta=0.001)
        self.assertAlmostEqual(self.table["cost_mde"]["n48_k3_a0.0167"], 0.085, delta=0.001)

    def test_bootstrap_bound_agrees_with_normal_bound(self):
        normal = power.ni_power(48, 3, 4, sims=400, seed=99)
        boot = power.ni_power(48, 3, 4, sims=400, seed=99, method="bootstrap")
        self.assertAlmostEqual(normal, boot, delta=0.06)

    def test_mde_monotone(self):
        self.assertLess(power.cost_mde(60, 3), power.cost_mde(48, 3))
        self.assertLess(power.cost_mde(48, 5), power.cost_mde(48, 3))
        self.assertLess(power.cost_mde(48, 3, alpha=0.05), power.cost_mde(48, 3, alpha=0.0167))

    def test_choose_design(self):
        out = power.choose_design({"log_sd": 0.232, "beta_concentration": 1,
                                   "mean_solve": 0.8, "cost_per_session_usd": 0.5},
                                  budget_usd=10000, sims=800)
        c = out["chosen"]
        self.assertIsNotNone(c)
        self.assertLessEqual(c["cost_mde_holm"], power.MDE_TARGET)
        self.assertGreaterEqual(c["ni_power"], power.NI_POWER_TARGET)
        # the smallest qualifying k wins
        smaller = [x for x in out["candidates"] if x["k"] < c["k"] and x["fits_budget"]
                   and x["cost_mde_holm"] <= power.MDE_TARGET
                   and x["ni_power"] >= power.NI_POWER_TARGET]
        self.assertEqual(smaller, [])
        none = power.choose_design({"log_sd": 0.6, "beta_concentration": 8,
                                    "cost_per_session_usd": 0.5}, budget_usd=50, sims=200)
        self.assertIsNone(none["chosen"])
        self.assertTrue(none["underpowered_ni"])

    def test_cli_usage(self):
        self.assertEqual(call(power.main, [])[0], 2)


if __name__ == "__main__":
    unittest.main()
