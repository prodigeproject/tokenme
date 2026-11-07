"""Statistics package (P2-5): bench/stats.py, validated on the audit data and by simulation.

The simulations use the cost model of bench/power.py (per-cell log SD
0.232, the audit's value) and fixed seeds, so they are deterministic.
"""
from __future__ import annotations

import itertools
import json
import math
import random
import unittest

from ._benchsupport import ROOT

import power  # noqa: E402
import stats  # noqa: E402

# report order of the 2026-11-03 audit (benchmark/recompute.py CASE_ORDER)
CASE_ORDER = ("prose_release", "prose_security", "prose_api", "prose_arch",
              "rtk_errors", "rtk_redact", "rtk_routes",
              "pony_strip_version", "pony_csv_column", "pony_dedupe")


def _luna2():
    """(tokenme_v4 totals, baseline totals) of runs_v4_luna_2 from the committed census."""
    hist = json.loads((ROOT / "benchmark" / "history" / "RUN_HISTORY.json")
                      .read_text(encoding="utf-8"))
    batch = [b for b in hist["batches"] if b["batch"].endswith("runs_v4_luna_2")][0]
    cells = batch["cells"]
    return ([cells["tokenme_v4"][c]["total"] for c in CASE_ORDER],
            [cells["baseline"][c]["total"] for c in CASE_ORDER])


def _brute_wilcoxon(d):
    """Two-sided exact p by enumerating every sign assignment."""
    d = [x for x in d if x != 0]
    ranks = stats._midranks([abs(x) for x in d])
    w = sum(r for r, x in zip(ranks, d) if x > 0)
    dist = [sum(r for r, s in zip(ranks, signs) if s)
            for signs in itertools.product((0, 1), repeat=len(d))]
    le = sum(1 for v in dist if v <= w + 1e-9) / len(dist)
    ge = sum(1 for v in dist if v >= w - 1e-9) / len(dist)
    return min(1.0, 2 * min(le, ge))


class AuditReproductionTest(unittest.TestCase):

    def test_reproduce_audit(self):
        """runs_v4_luna_2 (k=1): Wilcoxon 0.131, sign 0.754, bootstrap [-33.1%, +0.4%]."""
        t, b = _luna2()
        d = [x - y for x, y in zip(t, b)]
        w = stats.wilcoxon_exact(d)
        self.assertAlmostEqual(w["p_two_sided"], 0.131, delta=0.001)
        self.assertEqual((w["w_plus"], w["w_minus"]), (12.0, 43.0))
        s = stats.sign_test(d)
        self.assertAlmostEqual(s["p_two_sided"], 0.754, delta=0.001)
        self.assertEqual((s["lower"], s["higher"]), (6, 4))
        res = stats.cluster_bootstrap(
            list(zip(t, b)), lambda cl: sum(x for x, _ in cl) / sum(y for _, y in cl) - 1,
            B=10000, seed=12345)
        self.assertAlmostEqual(100 * res["lo"], -33.1, delta=0.1)
        self.assertAlmostEqual(100 * res["hi"], 0.4, delta=0.1)
        self.assertAlmostEqual(100 * res["estimate"], -15.81, delta=0.01)


class ExactTestsTest(unittest.TestCase):

    def test_wilcoxon_matches_enumeration_with_ties_and_zeros(self):
        rng = random.Random(3)
        for _ in range(30):
            d = [rng.choice((-3, -2, -1, 0, 1, 2, 2, 3)) for _ in range(rng.randint(1, 9))]
            self.assertAlmostEqual(stats.wilcoxon_exact(d)["p_two_sided"],
                                   _brute_wilcoxon(d), places=12, msg=d)

    def test_wilcoxon_one_sided_and_symmetry(self):
        d = [-5, -4, -3, -2, -1, 0.5]
        w = stats.wilcoxon_exact(d)
        self.assertLess(w["p_less"], 0.05)
        self.assertGreater(w["p_greater"], 0.9)
        self.assertEqual(stats.wilcoxon_exact([-x for x in d])["p_two_sided"],
                         w["p_two_sided"])
        self.assertEqual(stats.wilcoxon_exact([0, 0])["p_two_sided"], 1.0)

    def test_sign_test(self):
        self.assertAlmostEqual(stats.sign_test([1] * 9 + [-1])["p_two_sided"],
                               22 / 1024.0, places=12)
        self.assertEqual(stats.sign_test([1, -1])["p_two_sided"], 1.0)

    def test_holm(self):
        adj = stats.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertEqual(adj, {"a": 0.03, "c": 0.06, "b": 0.06})
        self.assertEqual(stats.holm([0.5, 0.001]), [0.5, 0.002])
        self.assertEqual(stats.holm([0.9, 0.8, 0.7]), [1.0, 1.0, 1.0])
        self.assertEqual(stats.holm([0.3, 0.2, 0.01]), [0.4, 0.4, 0.03])

    def test_t_and_tost(self):
        self.assertAlmostEqual(stats.t_cdf(2.2621571628, 9), 0.975, places=6)
        self.assertAlmostEqual(stats.t_cdf(-1.6448536, 10 ** 6), 0.05, places=4)
        self.assertAlmostEqual(stats.t_quantile(0.975, 9), 2.2621571628, places=6)
        eq = stats.tost([0.01, -0.02, 0.03, 0.0, 0.01, -0.01], -0.1, 0.1)
        self.assertLess(eq["p_tost"], 0.05)
        far = stats.tost([0.2, 0.25, 0.18, 0.22], -0.1, 0.1)
        self.assertGreater(far["p_tost"], 0.5)

    def test_point_estimates(self):
        self.assertAlmostEqual(stats.geo_mean_ratio([2, 8], [4, 4]), 1.0)
        self.assertEqual(stats.trimmed_mean([1, 2, 3, 4, 100], 0.2), 3.0)
        with self.assertRaises(ValueError):
            stats.log_ratios([0], [1])
        self.assertIsNone(stats.ratio_of_sums([1, 2], [0, 0]))
        self.assertEqual(stats.ratio_of_sums([1, 2], [1, 2]), 1.0)


class BootstrapTest(unittest.TestCase):

    def test_two_stage_is_wider_than_tasks_only(self):
        rng = random.Random(5)
        clusters = [[rng.gauss(0, 0.2) for _ in range(3)] for _ in range(30)]

        def mean_of_means(cl):
            return sum(sum(c) / len(c) for c in cl) / len(cl)
        one = stats.cluster_bootstrap(clusters, mean_of_means, B=2000, seed=1)
        two = stats.cluster_bootstrap(clusters, mean_of_means, B=2000, seed=1,
                                      resample_repeats=True)
        self.assertGreater(two["hi"] - two["lo"], one["hi"] - one["lo"])

    def test_expanded_level(self):
        self.assertGreater(stats.expanded_level(0.95, 10), 0.95)
        self.assertAlmostEqual(stats.expanded_level(0.95, 10 ** 6), 0.95, places=4)
        r = stats.mean_bootstrap([0.1, 0.2, 0.3], B=500, seed=1, sides="lower")
        self.assertIsNone(r["hi"])
        self.assertLessEqual(r["lo"], 0.2)


class SimulationTest(unittest.TestCase):
    """Instrument validity: coverage, Holm null rate and the A/A rule."""

    def test_coverage(self):
        """n=48, k=3, log SD 0.232, true ratio 0.92: the 95% CI covers in 93-97%."""
        cov = power.ci_coverage(n=48, k=3, log_sd=0.232, ratio=0.92, sims=1000)
        self.assertGreaterEqual(cov, 0.93)
        self.assertLessEqual(cov, 0.97)

    def test_null(self):
        """True ratio 1.00: Holm rejection rate across a 3-arm family is at most 5.5%."""
        self.assertLessEqual(power.holm_null_rate(arms=3), 0.055)

    def test_aa_rule(self):
        """The 99%-CI A/A rule falsely invalidates at most 2% (a +-3% window: about 27%)."""
        ci_rule, window = power.aa_false_invalidation(n=48, k=3, log_sd=0.232, sims=5000)
        self.assertLessEqual(ci_rule, 0.02)
        self.assertGreater(window, 0.20)
        self.assertLess(window, 0.35)
        # the window rate matches its closed form 2 * (1 - Phi(log 1.03 / se))
        se = math.sqrt(2.0 / 3) * 0.232 / math.sqrt(48)
        closed = 2 * (1 - stats._NORMAL.cdf(math.log(1.03) / se))
        self.assertAlmostEqual(window, closed, delta=0.03)


if __name__ == "__main__":
    unittest.main()
