"""Benchmark runner (P2-1): bench/runner.py with the MOCK agent only.

No test here spawns a host CLI or makes an API call: --agent real is
refused without TOKENME_BENCH_ALLOW_SPEND=1, and every run uses the mock
backend, whose usage goes through the real P1-4 ledger and pricing code.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from ._benchsupport import (ARMS4, BENCH, GIT, ROOT, call, design, git, make_repo, pack,
                            sandbox_env, sandboxed, write_json)

import analyze  # noqa: E402
import ledger  # noqa: E402
import runner  # noqa: E402


class _Tmp(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def run_design(self, d, *extra, root="out"):
        path = write_json(self.tmp / ("design-%s.json" % root), d)
        return call(runner.main, ["--design", str(path), "--result-root",
                                  str(self.tmp / root), "--quiet"] + list(extra))


@unittest.skipUnless(GIT, "git not installed")
class ConfirmatoryTest(_Tmp):

    def setUp(self):
        super().setUp()
        self.repo, self.prereg = make_repo(self.tmp)

    def confirm(self):
        return call(runner.main, ["--prereg", str(self.prereg), "--confirmatory",
                                  "--repo", str(self.repo), "--result-root",
                                  str(self.tmp / "out"), "--quiet"])

    def test_clean_tree_runs_confirmatory(self):
        rc, out, err = self.confirm()
        self.assertEqual(rc, 0, err)
        man = json.loads((self.tmp / "out" / "run-cc-confirm-test.json").read_text("utf-8"))
        self.assertEqual(man["mode"], "CONFIRMATORY")
        self.assertEqual(len(man["prereg_sha256"]), 64)
        recs = ledger.read_records(self.tmp / "out" / ledger.ATTEMPTS)
        self.assertEqual(len(recs), 3 * 4)
        self.assertTrue(all(r["mode"] == "CONFIRMATORY" for r in recs))

    def test_dirty_tree_refuses(self):
        (self.repo / "bench" / "analyze.py").write_text("# edited\n", encoding="utf-8")
        rc, out, err = self.confirm()
        self.assertEqual(rc, 2)
        self.assertIn("dirty tree", err)
        self.assertFalse((self.tmp / "out" / ledger.ATTEMPTS).exists())

    def test_prereg_mismatch(self):
        """Editing bench/analyze.py after the prereg commit makes the runner exit 2."""
        p = self.repo / "bench" / "analyze.py"
        p.write_text(p.read_text(encoding="utf-8") + "\n# tweak after prereg\n",
                     encoding="utf-8")
        git(self.repo, "commit", "-qam", "tweak analysis after prereg")
        rc, out, err = self.confirm()
        self.assertEqual(rc, 2)
        self.assertIn("prereg mismatch: bench/analyze.py", err)

    def test_missing_charter_refuses(self):
        git(self.repo, "rm", "-q", "bench/charter.json")
        git(self.repo, "commit", "-qm", "drop charter")
        rc, out, err = self.confirm()
        self.assertEqual(rc, 2)
        self.assertIn("missing charter", err)

    def test_confirmatory_needs_prereg(self):
        d = write_json(self.tmp / "d.json", design(self.repo / "packs" / "dev.json"))
        rc, out, err = call(runner.main, ["--design", str(d), "--confirmatory",
                                          "--result-root", str(self.tmp / "o")])
        self.assertEqual(rc, 2)


class RunnerTest(_Tmp):

    def setUp(self):
        super().setUp()
        self.pack = write_json(self.tmp / "pack.json", pack(3))

    def test_retry_appends(self):
        """A pre-API infrastructure failure plus a retry gives attempts 1 and 2."""
        p1 = write_json(self.tmp / "p1.json", pack(1))
        d = design(p1, arms=[{"id": "normal", "family": "control"}])
        rc, out, err = self.run_design(d, "--mock-infra-fail", "r1-t00-normal:1")
        self.assertEqual(rc, 0, err)
        root = self.tmp / "out"
        lines = (root / ledger.ATTEMPTS).read_bytes().splitlines()
        self.assertEqual(len(lines), 2)
        a1, a2 = [json.loads(x) for x in lines]
        self.assertEqual((a1["attempt"], a2["attempt"]), (1, 2))
        self.assertEqual(a1["status"], "infra_pre_api")
        self.assertFalse(a1["api_called"])
        self.assertFalse(a1["terminal"])
        self.assertEqual(a2["status"], "ok")
        self.assertTrue(a2["terminal"])
        # nothing deleted: both attempt directories and results are kept
        for n in (1, 2):
            self.assertTrue((root / "cells" / "r1-t00-normal" / ("attempt-%d" % n)
                             / "result.json").is_file())
        itt = analyze.itt_attempts(ledger.read_records(root / ledger.ATTEMPTS))
        self.assertEqual([r["attempt"] for r in itt], [1, 2])
        cells = analyze.cell_table(itt)
        self.assertEqual(len(cells), 1)
        self.assertEqual(cells[0]["attempts"], 2)

    def test_retries_stop_at_max(self):
        p1 = write_json(self.tmp / "p1.json", pack(1))
        d = design(p1, arms=[{"id": "normal", "family": "control"}])
        rc, out, err = self.run_design(d, "--mock-infra-fail", "r1-t00-normal:9")
        self.assertEqual(rc, 0, err)
        recs = ledger.read_records(self.tmp / "out" / ledger.ATTEMPTS)
        self.assertEqual([r["attempt"] for r in recs], [1, 2, 3])       # max_retries 2
        self.assertEqual([r["terminal"] for r in recs], [False, False, True])

    def test_budget_stop(self):
        """$0.10 per cell, 4-cell blocks, $1.05 cap: stop after 2 blocks (8 cells), exit 0."""
        rc, out, err = self.run_design(design(self.pack), "--mock-cell-usd", "0.10",
                                       "--budget-usd", "1.05")
        self.assertEqual(rc, 0, err)
        root = self.tmp / "out"
        recs = ledger.read_records(root / ledger.ATTEMPTS)
        self.assertEqual(len(recs), 8)
        self.assertAlmostEqual(sum(r["cost_usd"] for r in recs), 0.8, places=9)
        self.assertTrue(all(r["price_source"].startswith("price_table:tokenme-mock-1")
                            for r in recs))
        blocks = {(r["repeat"], r["block"]) for r in recs}
        self.assertEqual(len(blocks), 2)
        events = ledger.read_records(root / ledger.EVENTS)
        kinds = [e["kind"] for e in events]
        self.assertIn("budget_stop", kinds)
        self.assertEqual(events[-1]["kind"], "run_end")
        self.assertEqual(events[-1]["status"], "budget_stop")
        self.assertEqual(call(ledger.main, ["verify", str(root)])[0], 0)

    def test_schedule_seeded(self):
        """Same seed: byte-identical schedule; mock dry run on both hosts: complete ledger."""
        d = write_json(self.tmp / "d.json", design(self.pack, k=3, seed=42))
        a = call(runner.main, ["--design", str(d), "--print-schedule"])
        b = call(runner.main, ["--design", str(d), "--print-schedule"])
        self.assertEqual(a[0], 0)
        s1 = runner.schedule_bytes(runner.build_schedule(["t00", "t01", "t02"],
                                                         [x["id"] for x in ARMS4], 3, 42))
        s2 = runner.schedule_bytes(runner.build_schedule(["t02", "t00", "t01"],
                                                         [x["id"] for x in ARMS4][::-1], 3, 42))
        self.assertEqual(s1, s2)
        s3 = runner.schedule_bytes(runner.build_schedule(["t00", "t01", "t02"],
                                                         [x["id"] for x in ARMS4], 3, 43))
        self.assertNotEqual(s1, s3)
        sched = json.loads(s1)
        self.assertEqual(len(sched), 9)
        for blk in sched:                               # complete blocks
            self.assertEqual(sorted(blk["arms"]), sorted(x["id"] for x in ARMS4))
        for r in (1, 2, 3):
            self.assertEqual(sorted(b["task"] for b in sched if b["repeat"] == r),
                             ["t00", "t01", "t02"])
        # byte-identical through a subprocess too (separate interpreter)
        env = sandbox_env(self.tmp / "env2")
        outs = [subprocess.run([sys.executable, str(BENCH / "runner.py"), "--design", str(d),
                                "--print-schedule"], stdout=subprocess.PIPE, env=env,
                               timeout=120).stdout for _ in range(2)]
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[0].strip(), s1)
        for host in ("claude-code", "codex"):
            with self.subTest(host=host):
                rc, out, err = self.run_design(design(self.pack, host=host, k=2), root=host)
                self.assertEqual(rc, 0, err)
                root = self.tmp / host
                self.assertEqual(call(ledger.main, ["verify", str(root)])[0], 0)
                recs = ledger.read_records(root / ledger.ATTEMPTS)
                self.assertEqual(len(recs), 3 * 4 * 2)
                self.assertEqual({r["cell_id"] for r in recs if r["terminal"]},
                                 {runner.cell_id(r, t, a["id"]) for r in (1, 2)
                                  for t in ("t00", "t01", "t02") for a in ARMS4})
                self.assertTrue(all(r["usage"]["basis"] == "raw_provider" for r in recs))
                self.assertTrue(all(r["usage"]["tool_calls"] == 2 for r in recs))
                delivery = {r["arm"]: r["delivery"] for r in recs}
                self.assertEqual(delivery["normal"], "none")
                self.assertEqual(delivery["tm_c2"], "plugin-sessionstart"
                                 if host == "claude-code" else "agents-md")

    def test_exploratory_stamp_and_no_overwrite(self):
        rc, out, err = self.run_design(design(self.pack, run_id="x1"))
        self.assertEqual(rc, 0, err)
        man = json.loads((self.tmp / "out" / "run-x1.json").read_text("utf-8"))
        self.assertEqual(man["mode"], "EXPLORATORY")
        self.assertIsNone(man["prereg_sha256"])
        recs = ledger.read_records(self.tmp / "out" / ledger.ATTEMPTS)
        self.assertTrue(all(r["mode"] == "EXPLORATORY" for r in recs))
        before = (self.tmp / "out" / ledger.ATTEMPTS).read_bytes()
        rc, out, err = self.run_design(design(self.pack, run_id="x1"))
        self.assertEqual(rc, 2)
        self.assertIn("--resume", err)
        rc, out, err = self.run_design(design(self.pack, run_id="x2"))
        self.assertEqual(rc, 2)
        self.assertIn("another run", err)
        self.assertEqual((self.tmp / "out" / ledger.ATTEMPTS).read_bytes(), before)
        # resume of a finished run adds nothing
        rc, out, err = self.run_design(design(self.pack, run_id="x1"), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.tmp / "out" / ledger.ATTEMPTS).read_bytes(), before)

    def test_resume_after_budget_stop_continues(self):
        d = design(self.pack, run_id="b1")
        self.run_design(d, "--mock-cell-usd", "0.10", "--budget-usd", "0.45")
        n1 = len(ledger.read_records(self.tmp / "out" / ledger.ATTEMPTS))
        self.assertEqual(n1, 4)
        rc, out, err = self.run_design(d, "--mock-cell-usd", "0.10", "--resume")
        self.assertEqual(rc, 0, err)
        recs = ledger.read_records(self.tmp / "out" / ledger.ATTEMPTS)
        self.assertEqual(len(recs), 12)
        self.assertEqual(len({r["cell_id"] for r in recs}), 12)

    def test_real_agent_needs_spend_opt_in(self):
        rc, out, err = self.run_design(design(self.pack), "--agent", "real")
        self.assertEqual(rc, 2)
        self.assertIn(runner.ALLOW_SPEND_ENV, err)

    def test_host_mismatch_refused(self):
        rc, out, err = self.run_design(design(self.pack, host="codex"), "--host", "claude-code")
        self.assertEqual(rc, 2)

    def test_concurrent_lock(self):
        """A second runner on the same result root exits 2 while the first holds the lock."""
        root = self.tmp / "locked"
        d = write_json(self.tmp / "d.json", design(self.pack))
        with ledger.RootLock(root):
            r = subprocess.run([sys.executable, str(BENCH / "runner.py"), "--design", str(d),
                                "--result-root", str(root), "--quiet"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=sandbox_env(self.tmp / "env3"), timeout=120)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(b"locked", r.stderr)
        self.assertFalse((root / ledger.ATTEMPTS).exists())


class LegacyRunnerTest(unittest.TestCase):

    def test_provider_total_run_refuses_new_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, str(ROOT / "benchmark" / "provider_total" /
                                                    "run.py"), "--result-root", tmp],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=sandbox_env(pathlib.Path(tmp) / "env"), timeout=120)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(b"bench/runner.py", r.stderr)
            self.assertEqual(os.listdir(tmp), ["env"])


if __name__ == "__main__":
    unittest.main()
