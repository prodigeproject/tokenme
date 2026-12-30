"""Phase 2 review findings (P2-1, P2-2, P2-3/4, P2-5): bench/ regressions.

Every run here uses the MOCK agent; nothing spawns a host CLI or calls an API.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from ._benchsupport import (ARMS4, BENCH, GIT, ROOT, call, design, git, make_repo, needs_py310,
                            needs_toml, pack, sandbox_env, sandboxed, write_json)

import analyze  # noqa: E402
import ledger  # noqa: E402
import prereg  # noqa: E402
import report  # noqa: E402
import runner  # noqa: E402

for _sub in ("tasks", "score"):
    if str(BENCH / _sub) not in sys.path:
        sys.path.insert(1, str(BENCH / _sub))
import packlib  # noqa: E402
import score as scoring  # noqa: E402


class _Tmp(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.pack = write_json(self.tmp / "pack.json", pack(3))

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def run_design(self, d, *extra, root="out"):
        path = write_json(self.tmp / ("design-%s.json" % root), d)
        return call(runner.main, ["--design", str(path), "--result-root",
                                  str(self.tmp / root), "--quiet"] + list(extra))

    def recs(self, root="out"):
        return ledger.read_records(self.tmp / root / ledger.ATTEMPTS)

    def events(self, root="out"):
        return ledger.read_records(self.tmp / root / ledger.EVENTS)


class CodexDeliveryScoringTest(unittest.TestCase):
    """P2-3/P2-4 review: Codex's AGENTS.md must not fail diff hygiene."""

    def test_p2_review_codex_agents_md_is_baseline(self):
        from hosts import codex
        flipped = []
        for name in ("example", "dev"):
            pk = packlib.load(packlib.resolve(name))
            for task in pk["tasks"][:12]:
                with tempfile.TemporaryDirectory() as tmp:
                    ws = os.path.join(tmp, "ws")
                    packlib.materialize(task, ws)
                    packlib.apply_solution(ws, task["reference_solution"])
                    msg = task["reference_solution"].get("message", "")
                    if not scoring.score_cell(task, ws, msg)["solved"]:
                        continue
                    before = runner._snapshot(ws)
                    codex.deliver({"kind": "policy", "id": "C2"}, ws, {}, "p", str(ROOT))
                    delivered = runner._delivered(ws, before)
                    self.assertEqual(sorted(delivered), ["AGENTS.md"])
                    if not scoring.score_cell(task, ws, msg, delivered=delivered)["solved"]:
                        flipped.append(task["id"])
        self.assertEqual(flipped, [])

    def test_p2_review_session_edits_to_delivered_file_still_count(self):
        pk = packlib.load(packlib.resolve("example"))
        task = pk["tasks"][0]
        with tempfile.TemporaryDirectory() as tmp:
            ws = os.path.join(tmp, "ws")
            packlib.materialize(task, ws)
            packlib.apply_solution(ws, task["reference_solution"])
            msg = task["reference_solution"].get("message", "")
            with open(os.path.join(ws, "AGENTS.md"), "w", encoding="utf-8") as f:
                f.write("policy\n")
            delivered = {"AGENTS.md": "policy\n"}
            r = scoring.score_cell(task, ws, msg, delivered=delivered)
            self.assertNotIn("new_file:AGENTS.md", r["reasons"])
            # a file the session added next to it is still a new file
            with open(os.path.join(ws, "extra_helper.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            r = scoring.score_cell(task, ws, msg, delivered=delivered)
            self.assertIn("new_file:extra_helper.py", r["reasons"])


class ResumeTest(_Tmp):
    """P2-1 review: --resume must continue the same design and survive a crash."""

    def test_p2_review_resume_with_changed_design_refused(self):
        d = design(self.pack, run_id="rr", seed=7, k=1)
        rc, out, err = self.run_design(d, "--mock-cell-usd", "0.05", "--budget-usd", "0.25")
        self.assertEqual(rc, 0, err)
        n = len(self.recs())
        d2 = design(self.pack, run_id="rr", seed=99, k=3, arms=ARMS4[:2])
        rc, out, err = self.run_design(d2, "--resume")
        self.assertEqual(rc, 2)
        for key in ("arms", "k", "seed", "schedule_sha256"):
            self.assertIn(key, err)
        self.assertEqual(len(self.recs()), n)
        rc, out, err = self.run_design(d, "--resume")
        self.assertEqual(rc, 0, err)

    def test_p2_review_resume_after_crash_mid_cell(self):
        p1 = write_json(self.tmp / "p1.json", pack(1))
        d = design(p1, arms=[{"id": "normal", "family": "control"}], run_id="rc")
        orig = runner.MockAgent.run

        def crash(self_, host, cell, attempt, *a, **kw):
            if attempt == 2:
                raise KeyboardInterrupt("simulated runner crash")
            return orig(self_, host, cell, attempt, *a, **kw)

        with mock.patch.object(runner.MockAgent, "run", crash):
            with self.assertRaises(KeyboardInterrupt):
                self.run_design(d, "--mock-infra-fail", "r1-t00-normal:1")
        self.assertEqual([(r["attempt"], r["terminal"]) for r in self.recs()], [(1, False)])
        self.assertEqual(self.events()[-1]["status"], "error")
        rc, out, err = self.run_design(d, "--resume")
        self.assertEqual(rc, 0, err)
        recs = self.recs()
        self.assertEqual([(r["attempt"], r["status"]) for r in recs],
                         [(1, "infra_pre_api"), (2, "orphaned"), (3, "ok")])
        self.assertTrue(recs[-1]["terminal"])
        self.assertEqual(call(ledger.main, ["verify", str(self.tmp / "out")])[0], 0)

    def test_p2_review_exception_in_cell_is_recorded(self):
        p1 = write_json(self.tmp / "p1.json", pack(1))
        d = design(p1, arms=[{"id": "normal", "family": "control"}])
        calls = []
        orig = runner.materialize

        def flaky(*a, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full (simulated)")
            return orig(*a, **kw)

        with mock.patch.object(runner, "materialize", flaky):
            rc, out, err = self.run_design(d)
        self.assertEqual(rc, 0, err)
        recs = self.recs()
        self.assertEqual([(r["attempt"], r["status"], r["terminal"]) for r in recs],
                         [(1, "infra_pre_api", False), (2, "ok", True)])
        self.assertIn("disk full", recs[0]["infra_error"])
        self.assertEqual(self.events()[-1]["kind"], "run_end")


class BudgetTest(_Tmp):
    """P2-1 review: the cap must hold from the first block on."""

    def test_p2_review_first_block_respects_cap(self):
        rc, out, err = self.run_design(design(self.pack), "--mock-cell-usd", "0.05",
                                       "--budget-usd", "0.1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.recs(), [])
        self.assertIn("budget_stop", [e["kind"] for e in self.events()])

    def test_p2_review_cap_checked_before_each_cell(self):
        # the prior estimate is too low ($0.01); cells cost $0.10; one worker
        d = design(self.pack, workers=1)
        rc, out, err = self.run_design(d, "--mock-cell-usd", "0.10", "--est-cell-usd", "0.01",
                                       "--budget-usd", "0.25")
        self.assertEqual(rc, 0, err)
        spent = sum(r["cost_usd"] for r in self.recs())
        self.assertLessEqual(spent, 0.25 + 1e-9)
        self.assertEqual(len(self.recs()), 2)
        stop = [e for e in self.events() if e["kind"] == "budget_stop"]
        self.assertTrue(stop and stop[0]["partial_block"])

    @needs_py310
    def test_p2_review_capped_real_run_needs_estimate(self):
        pk = packlib.load(packlib.EXAMPLE_PACK)
        pk["sealed"] = False                  # the seal gates are tested elsewhere
        pp = write_json(self.tmp / "pack" / "pack.json", pk)
        d = design(pp, arms=[{"id": "normal", "family": "control"}])
        with mock.patch.dict(os.environ, {runner.ALLOW_SPEND_ENV: "1"}), \
                mock.patch.object(runner.RealAgent, "run",
                                  side_effect=AssertionError("an agent was started")):
            rc, out, err = self.run_design(d, "--agent", "real", "--budget-usd", "5",
                                           "--binary", str(self.tmp / "no-such-cli"))
        self.assertEqual(rc, 2)
        self.assertIn("per-cell cost estimate", err)
        self.assertFalse((self.tmp / "out").exists())


class HeadAnchorTest(_Tmp):
    """P2-1 review: dropping trailing attempts must fail verify and analysis."""

    def test_p2_review_truncated_tail_detected(self):
        rc, out, err = self.run_design(design(self.pack, k=2))
        self.assertEqual(rc, 0, err)
        root = self.tmp / "out"
        self.assertEqual(call(ledger.main, ["verify", str(root)])[0], 0)
        path = root / ledger.ATTEMPTS
        lines = path.read_bytes().splitlines(True)
        path.write_bytes(b"".join(lines[:-3]))
        rc, out, err = call(ledger.main, ["verify", str(root)])
        self.assertEqual(rc, 1)
        self.assertIn("trailing lines removed", out)
        with self.assertRaises(analyze.AnalysisError):
            analyze.analyze(str(root), B=200)

    def test_p2_review_incomplete_run_not_complete(self):
        rc, out, err = self.run_design(design(self.pack), "--mock-cell-usd", "0.10",
                                       "--budget-usd", "0.45")
        self.assertEqual(rc, 0, err)
        rep = analyze.analyze(str(self.tmp / "out"), B=200)
        self.assertEqual(rep["run_status"], "budget_stop")
        self.assertLess(rep["cells_with_terminal_attempt"], rep["cells_planned"])


class PackGateTest(unittest.TestCase):
    """P2-2 review: pack C is gated whatever its sealed flag says."""

    def test_p2_review_pack_c_unsealed_refused(self):
        pk = json.loads((BENCH / "tasks" / "example_C" / "pack.json").read_text("utf-8"))
        pk["pack_id"] = "C"
        pk["sealed"] = False
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pack.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(pk, f)
            problems = runner.pack_gate_problems(pk, path, str(ROOT), {}, "mock")
        self.assertIn("pack C must be sealed (it declares sealed: false)", problems)
        self.assertTrue(any(p.startswith("seal:") for p in problems), problems)


class ArmSpecTest(unittest.TestCase):
    """P2-4 review: the prereg pins each arm's TOML spec."""

    @needs_toml
    def test_p2_review_prereg_pins_arm_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            pk = write_json(pathlib.Path(tmp) / "pack.json", pack(3))
            doc = prereg.build(design(pk, run_id="spec-1"), str(ROOT))
            self.assertEqual(prereg.validate(doc), [])
            c2 = [a for a in doc["arms"] if a["id"] == "tm_c2"][0]
            self.assertEqual(c2["spec"]["env"], {"TOKENME_POLICY": "C2"})
            self.assertEqual(c2["spec"]["activation"]["threshold"], 0.99)
            self.assertEqual(len(c2["spec_sha256"]), 64)
            self.assertEqual(prereg.spec_problems(doc, str(BENCH / "arms")), [])
            arms = pathlib.Path(tmp) / "arms"
            shutil.copytree(BENCH / "arms", arms)
            t = arms / "tm_c2.toml"
            t.write_text(t.read_text("utf-8").replace("threshold = 0.99", "threshold = 0.995"),
                         encoding="utf-8")
            problems = prereg.spec_problems(doc, str(arms))
            self.assertTrue(any("tm_c2.toml changed" in p for p in problems), problems)
            # CRLF in the working file is not a change
            t.write_bytes((BENCH / "arms" / "tm_c2.toml").read_bytes().replace(b"\r\n", b"\n")
                          .replace(b"\n", b"\r\n"))
            self.assertEqual(prereg.spec_problems(doc, str(arms)), [])

    def test_p2_review_runner_uses_prereg_spec_not_live_toml(self):
        arms = [{"id": "normal", "family": "control", "spec": {}},
                {"id": "tm_c2", "family": "decision",
                 "injection": {"kind": "policy", "id": "C2"},
                 "spec": {"env": {"TOKENME_POLICY": "C2", "PINNED": "1"},
                          "activation": {"probes": [], "threshold": 0.99}}}]
        out = runner.with_arm_specs(arms, "claude-code")
        c2 = [a for a in out if a["id"] == "tm_c2"][0]
        self.assertEqual(c2["env"], {"TOKENME_POLICY": "C2", "PINNED": "1"})
        self.assertEqual(c2["activation"]["probes"], [])
        self.assertNotIn("spec", c2)


@unittest.skipUnless(GIT, "git not installed")
class ConfirmatoryReviewTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.repo, self.prereg = make_repo(self.tmp)

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def _prereg(self, run_id, d):
        doc = prereg.build(d, str(self.repo))
        out = self.repo / "prereg" / run_id
        prereg.write(doc, str(out))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", run_id)
        return out / "prereg.json"

    def test_p2_review_contaminated_pack_refused(self):
        pk = pack(3)
        pk.update({"contaminated": True, "pack_id": "D"})
        write_json(self.repo / "packs" / "d.json", pk)
        path = self._prereg("cc-d", design("packs/d.json", run_id="cc-d", mode="confirmatory"))
        problems = prereg.check(str(path), str(self.repo))
        self.assertTrue(any("contaminated" in p for p in problems), problems)

    def test_p2_review_unknown_binary_sha_refused(self):
        d = design("packs/dev.json", run_id="cc-nobin", mode="confirmatory")
        del d["host"]["binary_sha256"]
        path = self._prereg("cc-nobin", d)
        self.assertEqual(json.loads(path.read_text("utf-8"))["host"]["binary_sha256"],
                         "unknown")
        problems = prereg.check(str(path), str(self.repo))
        self.assertTrue(any("binary sha256" in p for p in problems), problems)
        self.assertEqual(prereg.check(str(path), str(self.repo), require_binary=False), [])

    def test_p2_review_running_code_must_match_prereg(self):
        doc = json.loads(self.prereg.read_text("utf-8"))
        self.assertEqual(prereg.code_root_problems(doc, str(self.repo)), [])
        other = self.tmp / "other"
        shutil.copytree(self.repo, other, ignore=shutil.ignore_patterns(".git"))
        p = other / "bench" / "runner.py"
        p.write_text(p.read_text("utf-8") + "\n# modified runner\n", encoding="utf-8")
        problems = prereg.code_root_problems(doc, str(other))
        self.assertTrue(any("bench/runner.py" in x for x in problems), problems)

    def test_p2_review_prereg_check_stable_under_autocrlf(self):
        # a fresh checkout with core.autocrlf=true writes CRLF working files
        git(self.repo, "config", "core.autocrlf", "true")
        rels = ("prereg/cc-confirm-test/prereg.json", "bench/analyze.py")
        for rel in rels:
            (self.repo / rel).unlink()
        subprocess.run([GIT, "-C", str(self.repo), "checkout", "--"] + list(rels),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, timeout=60, check=True)
        self.assertIn(b"\r\n", self.prereg.read_bytes())
        self.assertEqual(prereg.check(str(self.prereg), str(self.repo)), [])


class ActivationGateReportTest(_Tmp):
    """P2-4 review: a non-activating competitor is not ranked in REPORT.md."""

    @needs_toml
    def test_p2_review_not_functional_competitor_unranked(self):
        d = design(self.pack, arms=["normal", "normal_b", "tm_c2", "squeez"], k=2)
        rc, out, err = self.run_design(d, "--mock-inactive", "squeez")
        self.assertEqual(rc, 0, err)
        rep = analyze.analyze(str(self.tmp / "out"), B=200)
        self.assertEqual(rep["not_functional"], ["squeez"])
        self.assertEqual(rep["itt"]["families"]["descriptive"], [])
        md = report.render(rep)
        row = [ln for ln in md.splitlines() if ln.startswith("| squeez ")][0]
        self.assertIn("not functional in this setup", row)
        self.assertNotIn("descriptive: ratio", row)


class ReadmeValidityTest(unittest.TestCase):
    """P2-5 review: README content only from a valid, complete run."""

    def _rep(self, **kw):
        rep = {"mode": "CONFIRMATORY", "agent": "real", "runs": ["r"], "prereg_sha256": "ab" * 32,
               "run_id": "r", "host": "claude-code", "run_status": "complete",
               "cells_planned": 4, "cells_with_terminal_attempt": 4, "aa_valid": True,
               "itt": {"families": {"decision": []}, "aa": [{"valid": True}]}}
        rep.update(kw)
        return rep

    def test_p2_review_readme_refuses_invalid_runs(self):
        report.readme_snippet(self._rep())
        # P4-3 review: the pre-declared budget stop is valid when at least
        # terminal_share_min (0.95) of the planned cells have a terminal attempt
        report.readme_snippet(self._rep(run_status="budget_stop"))
        for kw in ({"aa_valid": False}, {"aa_valid": None, "itt": {
                       "families": {"decision": []}, "aa": []}},
                   {"run_status": "budget_stop", "cells_with_terminal_attempt": 3},
                   {"run_status": "incomplete"}, {"cells_with_terminal_attempt": 3},
                   {"below_kpi": ["tm_c2"]},
                   {"itt": {"families": {"decision": []}, "aa": [{"valid": False}]}}):
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                with self.assertRaises(report.Refused):
                    report.readme_snippet(self._rep(**kw))


class LegacyDryRunTest(unittest.TestCase):

    def test_p2_review_provider_total_dry_run_works_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "root"
            r = subprocess.run([sys.executable, str(ROOT / "benchmark" / "provider_total" /
                                                    "run.py"), "--dry-run",
                                "--result-root", str(root)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=sandbox_env(pathlib.Path(tmp) / "env"), timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(b"baseline:", r.stdout)
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
