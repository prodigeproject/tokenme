"""P1-4: dated, cache-aware price table (tokenme/pricing.py).

The README cost formula on the runs_v4_luna_2 Normal arm must give the
published $0.056322. The census totals are committed (claims_audit.json);
the raw run is owner-machine only, so its leg skips on a clone.
Run: python -m unittest discover -s tests
"""
import datetime
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenme import pricing, provider  # noqa: E402

CLAIMS = ROOT / "benchmark" / "evidence" / "claims_audit.json"
RUN = ROOT / "benchmark" / "audit_10_case" / "runs_v4_luna_2" / "baseline"
LUNA = "gpt-5.6-luna"


class TestPriceTable(unittest.TestCase):
    def test_price_table_schema(self):
        rows = pricing.load_table()
        self.assertGreater(len(rows), 5)
        seen = set()
        for row in rows:
            with self.subTest(row.get("model")):
                self.assertEqual(pricing.validate_row(row), [])
                for f in pricing.FIELDS:
                    self.assertIn(f, row)
                datetime.date.fromisoformat(row["effective_date"])
                self.assertTrue(row["source_url"].startswith("https://"))
                self.assertTrue(row.get("verification"))
                key = (row["model"], row["effective_date"])
                self.assertNotIn(key, seen)
                seen.add(key)

    def test_validate_row_reports_problems(self):
        self.assertIn("missing output", pricing.validate_row(
            {"model": "m", "effective_date": "2026-01-01", "source_url": "x",
             "input": 1, "cached_input": 1, "cache_write_5m": 1, "cache_write_1h": 1}))
        self.assertIn("effective_date is not an ISO date", pricing.validate_row(
            dict(model="m", effective_date="01/02/2026", source_url="x", input=1,
                 cached_input=1, cache_write_5m=1, cache_write_1h=1, output=1)))

    def test_unverified_rows_are_labelled(self):
        _, src = pricing.cost({"input_tokens": 10, "cached_input_tokens": 0,
                               "output_tokens": 1}, LUNA, "2026-08-07")
        self.assertIn("(unverified)", src)


class TestCost(unittest.TestCase):
    def test_cost_regression_from_census(self):
        arm = json.loads(CLAIMS.read_text(encoding="utf-8"))[
            "runs"]["runs_v4_luna_2"]["arms"]["baseline"]
        usage = {"input_tokens": arm["input"], "cached_input_tokens": arm["cached_input"],
                 "cache_write_input_tokens": 0, "output_tokens": arm["output"]}
        usd, src = pricing.cost(usage, LUNA, "2026-08-07")
        self.assertEqual(round(usd, 6), 0.056322)
        self.assertEqual(round(usd, 6), arm["est_cost_usd"])
        self.assertTrue(src.startswith("price_table:gpt-5.6-luna@"))

    def test_cost_regression_from_raw_run(self):
        files = sorted(RUN.glob("*/usage.jsonl")) if RUN.is_dir() else []
        if len(files) != 10:
            self.skipTest("runs_v4_luna_2 is owner-machine only (gitignored)")
        total = 0.0
        for p in files:
            usd, _ = pricing.cost(provider.parse_codex_jsonl_ledger(p.read_bytes()),
                                  LUNA, "2026-08-07")
            total += usd
        self.assertEqual(round(total, 6), 0.056322)

    def test_claude_ledger_cost(self):
        led = provider.parse_claude_transcript_ledger(
            (ROOT / "tests" / "fixtures" / "transcripts" / "dedup.jsonl").read_bytes())
        usd, sources, unknown = pricing.ledger_cost(led, "2026-11-06")
        # opus 5.5: 3*4 + 200*5 + 800*8 + 5000*0.2 + 120*20 = 10812
        # sonnet 5.5: 2*2 + 7000*0.1 + 40*10 = 1104; haiku 4.5: 10 + 375 + 125 = 510
        self.assertAlmostEqual(usd, (10812 + 1104 + 510) / 1e6, places=12)
        self.assertEqual(unknown, [])
        self.assertEqual(len(sources), 3)

    def test_1h_cache_writes_cost_more_than_5m(self):
        five = {"input_tokens": 0, "cache_creation_5m_input_tokens": 1000000,
                "cache_creation_1h_input_tokens": 0, "cache_read_input_tokens": 0,
                "output_tokens": 0}
        hour = dict(five, cache_creation_5m_input_tokens=0,
                    cache_creation_1h_input_tokens=1000000)
        self.assertEqual(pricing.cost(five, "claude-opus-5-5")[0], 5.0)
        self.assertEqual(pricing.cost(hour, "claude-opus-5-5")[0], 8.0)

    def test_unknown_model_is_none(self):
        usd, src = pricing.cost({"input_tokens": 5, "output_tokens": 1}, "mystery-1")
        self.assertIsNone(usd)
        self.assertTrue(src.startswith("unknown"))
        led = provider.parse_claude_transcript_ledger(
            (ROOT / "tests" / "fixtures" / "transcripts" / "unknown_model.jsonl").read_bytes())
        usd, _, unknown = pricing.ledger_cost(led)
        self.assertIsNone(usd)
        self.assertEqual(unknown, ["claude-future-9"])

    def test_zero_usage_synthetic_model_costs_nothing(self):
        usage = dict.fromkeys(("input_tokens", "cache_creation_5m_input_tokens",
                               "cache_creation_1h_input_tokens",
                               "cache_read_input_tokens", "output_tokens"), 0)
        self.assertEqual(pricing.cost(usage, "<synthetic>"), (0.0, "no billable tokens"))

    def test_inconsistent_codex_usage_is_none(self):
        usd, src = pricing.cost({"input_tokens": 10, "cached_input_tokens": 40,
                                 "output_tokens": 1}, LUNA)
        self.assertIsNone(usd)
        self.assertIn("inconsistent", src)

    def test_dated_rows_and_snapshot_ids(self):
        table = [dict(model="m-1", effective_date="2026-01-01", source_url="x", input=1,
                      cached_input=0, cache_write_5m=0, cache_write_1h=0, output=0),
                 dict(model="m-1", effective_date="2026-06-01", source_url="x", input=2,
                      cached_input=0, cache_write_5m=0, cache_write_1h=0, output=0)]
        u = {"input_tokens": 1000000, "cached_input_tokens": 0, "output_tokens": 0}
        self.assertEqual(pricing.cost(u, "m-1", "2026-03-01", table)[0], 1.0)
        self.assertEqual(pricing.cost(u, "m-1", "2026-07-01", table)[0], 2.0)
        self.assertEqual(pricing.cost(u, "m-1-20260701", "2026-07-01", table)[0], 2.0)
        usd, src = pricing.cost(u, "M-1[1m]", "2025-01-01", table)
        self.assertEqual(usd, 1.0)
        self.assertIn("predates", src)
        self.assertIsNone(pricing.cost(u, "m-10", "2026-07-01", table)[0])


if __name__ == "__main__":
    unittest.main()
