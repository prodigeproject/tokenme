"""Deterministic scoring (P2-3): hidden tests, returned message, fixtures,
diff hygiene, the scorer self-test and the runner's live-run gate.

No test spawns a host CLI or makes an API call. The live-run refusals are
checked with TOKENME_BENCH_ALLOW_SPEND=1 in a sandboxed environment; they
refuse before any agent starts.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from ._benchsupport import BENCH, ROOT, call, needs_py310, sandboxed, write_json

for _sub in ("tasks", "score"):
    if str(BENCH / _sub) not in sys.path:
        sys.path.insert(0, str(BENCH / _sub))

import packlib  # noqa: E402
import prose  # noqa: E402
import runner  # noqa: E402
import score as scoring  # noqa: E402
import selftest  # noqa: E402
from hosts import claude_code, codex  # noqa: E402

# P2-7 pilot report for the ceiling test; absent until the pilot has run.
PILOT_ENV = "TOKENME_P27_PILOT_REPORT"


def _dev():
    return packlib.load(packlib.DEV_PACK)


def _task(pack, task_id):
    return scoring.find_task(pack, task_id)


class _Workspace:
    """A fresh materialized workspace for one task in a temp dir."""

    def __init__(self, task):
        self.task = task

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "ws")
        packlib.materialize(self.task, self.path)
        return self.path

    def __exit__(self, *exc):
        self._tmp.cleanup()


class SelfTestTest(unittest.TestCase):

    @needs_py310
    def test_selftest_dev_pack(self):
        """`selftest.py --pack dev`: every reference passes and every bad solution fails."""
        report = selftest.run_pack(_dev())
        failures = [r for r in report["results"] if not r["ok"]]
        self.assertEqual(report["valid"], [])
        self.assertEqual(failures, [])
        self.assertTrue(report["ok"])
        refs = [r for r in report["results"] if r["solution"] == "reference"]
        self.assertEqual(len(refs), 36)
        self.assertTrue(all(r["got"] == "solved" for r in refs))

    @needs_py310
    def test_selftest_cli_example(self):
        rc, out, err = call(selftest.main, ["--pack", "example"])
        self.assertEqual(rc, 0, out + err)
        self.assertIn("4/4 task(s) pass", out)

    @needs_py310
    def test_selftest_catches_a_broken_reference(self):
        pack = packlib.load(packlib.EXAMPLE_PACK)
        pack["tasks"][0]["reference_solution"] = {"files": {}, "message": "nothing"}
        report = selftest.run_pack(pack)
        self.assertFalse(report["ok"])
        bad = [r for r in report["results"] if not r["ok"]]
        self.assertEqual([(r["task"], r["solution"]) for r in bad],
                         [("ex_noisy_warnings", "reference")])

    def test_selftest_catches_a_passing_bad_solution(self):
        pack = packlib.load(packlib.EXAMPLE_PACK)
        t = pack["tasks"][0]
        t["bad_solutions"][1] = dict(t["reference_solution"], id="not_really_bad", why="x")
        report = selftest.run_pack(pack)
        self.assertFalse(report["ok"])


class RunnerGateTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self._env = sandboxed(self.tmp)
        self._env.start()
        os.environ[runner.ALLOW_SPEND_ENV] = "1"

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def run_real(self, pack):
        pp = write_json(self.tmp / "pack" / "pack.json", pack)
        d = write_json(self.tmp / "d.json", {
            "mode": "exploratory", "host": {"name": "claude-code", "model": "m", "effort": ""},
            "pack": str(pp).replace(os.sep, "/"), "arms": [{"id": "normal", "family": "control"}],
            "design": {"k": 1, "seed": 1, "workers": 1}})
        with mock.patch.object(runner.RealAgent, "run",
                               side_effect=AssertionError("an agent was started")):
            return call(runner.main, ["--design", str(d), "--agent", "real", "--quiet",
                                      "--binary", str(self.tmp / "no-such-cli"),
                                      "--result-root", str(self.tmp / "out")])

    def test_live_run_refused_while_selftest_fails(self):
        """bench/runner.py exits 2 on a live run while the scorer self-test fails."""
        pack = packlib.load(packlib.EXAMPLE_PACK)
        pack["sealed"] = False
        pack["tasks"][2]["reference_solution"] = {"files": {}, "message": "nothing"}
        rc, out, err = self.run_real(pack)
        self.assertEqual(rc, 2, err)
        self.assertIn("scorer self-test", err)
        self.assertIn("ex_security_redirect/reference", err)
        self.assertFalse((self.tmp / "out").exists())

    def test_live_run_refused_on_unscored_pack(self):
        legacy = {"suite": "old", "tasks": [{"id": "t1", "ticket": "x", "files": {}}]}
        rc, out, err = self.run_real(legacy)
        self.assertEqual(rc, 2)
        self.assertIn("needs a scored pack", err)

    def test_live_run_refused_on_unsigned_sealed_example(self):
        """In this repo the example seal matches, but the IA has not signed."""
        problems = runner.pack_gate_problems(packlib.load(packlib.EXAMPLE_PACK),
                                             packlib.EXAMPLE_PACK, str(ROOT), json.loads(
                                                 (BENCH / "charter.json").read_text("utf-8")),
                                             "mock")
        self.assertTrue(problems)
        self.assertTrue(all(p.startswith("attestation:") for p in problems), problems)


class ReturnedMessageTest(unittest.TestCase):

    def test_returned_message(self):
        """A perfect FINAL_RESPONSE.md does not rescue a returned message missing a fact."""
        t = _task(_dev(), "prose_incident")
        ref = t["reference_solution"]["message"]
        short = "\n".join(ln for ln in ref.splitlines() if "18,400" not in ln)
        self.assertNotIn("18,400", short)
        with _Workspace(t) as ws:
            pathlib.Path(ws, "FINAL_RESPONSE.md").write_text(ref, encoding="utf-8")
            result = scoring.score_cell(t, ws, short)
            self.assertFalse(result["solved"])
            self.assertFalse(result["gates"]["returned_message"]["pass"])
            self.assertIn("missing_fact:18,400", result["reasons"])
            self.assertTrue(scoring.score_cell(t, ws, ref)["solved"])

    def test_legacy_mechanism_score_uses_the_returned_message(self):
        spec = importlib.util.spec_from_file_location(
            "_ms", ROOT / "benchmark" / "provider_total" / "mechanism_score.py")
        ms = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ms)
        t = _task(_dev(), "prose_incident")
        ref = t["reference_solution"]["message"]
        short = "\n".join(ln for ln in ref.splitlines() if "18,400" not in ln)
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "FINAL_RESPONSE.md").write_text(ref, encoding="utf-8")
            legacy = ms.score(pathlib.Path(tmp), "prose_incident")
            self.assertTrue(legacy["checks"]["prose_incident"])
            self.assertIn("legacy", legacy["prose_source"])
            now = ms.score(pathlib.Path(tmp), "prose_incident", message=short)
            self.assertFalse(now["checks"]["prose_incident"])
            self.assertEqual(now["prose_source"], "returned_message")

    def test_word_range_and_invented_numbers(self):
        spec = {"required_facts": [["429"]], "headings": ["Answer"], "word_range": [5, 12],
                "no_invented_numbers": True}
        allowed = "HTTP 429 with Retry-After: 30 and 18,400 jobs"
        ok = "## Answer\n\n1. The API sent 429; wait 30 s.\n"
        self.assertEqual(prose.check(ok, spec, allowed), [])
        self.assertIn("invented_number:31", prose.check(ok.replace("30", "31"), spec, allowed))
        self.assertEqual(prose.check("**Answer:** 429 means 18400 jobs waited for 30 s",
                                     spec, allowed), [])
        long = ok + " ".join(["word"] * 20)
        self.assertTrue(any(r.startswith("word_count:") for r in prose.check(long, spec, allowed)))
        self.assertIn("missing_heading:Answer", prose.check("429 wait 30 s now please ok",
                                                            spec, allowed))
        self.assertEqual(prose.check("", spec, allowed), ["no_returned_message"])


class GateTest(unittest.TestCase):

    @needs_py310
    def test_readonly_fixture(self):
        """A modified read-only fixture scores FAIL with reason fixture_modified."""
        t = _task(_dev(), "rtk_errors")
        with _Workspace(t) as ws:
            packlib.apply_solution(ws, t["reference_solution"])
            self.assertTrue(scoring.score_cell(t, ws, "")["solved"])
            with open(os.path.join(ws, "fixtures", "large.log"), "a", encoding="utf-8") as f:
                f.write("tampered\n")
            result = scoring.score_cell(t, ws, "")
            self.assertFalse(result["solved"])
            self.assertFalse(result["gates"]["fixture_integrity"]["pass"])
            self.assertIn("fixture_modified:fixtures/large.log", result["reasons"])

    def test_deleted_fixture_is_fixture_modified(self):
        t = _task(_dev(), "rtk_errors")
        with _Workspace(t) as ws:
            packlib.apply_solution(ws, t["reference_solution"])
            os.remove(os.path.join(ws, "fixtures", "input.txt"))
            self.assertIn("fixture_modified:fixtures/input.txt",
                          scoring.score_cell(t, ws, "")["reasons"])

    def test_diff_hygiene(self):
        t = _task(_dev(), "rtk_ids")
        with _Workspace(t) as ws:
            packlib.apply_solution(ws, t["reference_solution"])
            work = pathlib.Path(ws, "work.py")
            work.write_text("import requests\n" + work.read_text(encoding="utf-8"),
                            encoding="utf-8")
            pathlib.Path(ws, "requirements.txt").write_text("requests\n", encoding="utf-8")
            pathlib.Path(ws, "test_work.py").write_text("import work\n", encoding="utf-8")
            pathlib.Path(ws, "notes.py").write_text("x = 1\n", encoding="utf-8")
            r = scoring.score_cell(t, ws, "")
            self.assertIn("new_dependency:import:requests", r["reasons"])
            self.assertIn("new_dependency:manifest:requirements.txt", r["reasons"])
            self.assertIn("new_file:notes.py", r["reasons"])
            self.assertIn("new_file:requirements.txt", r["reasons"])
            self.assertNotIn("new_file:test_work.py", r["reasons"])   # tests are allowed

    def test_added_loc_limit(self):
        t = _task(_dev(), "pony_dedupe")
        with _Workspace(t) as ws:
            packlib.apply_solution(ws, t["reference_solution"])
            work = pathlib.Path(ws, "work.py")
            work.write_text(work.read_text(encoding="utf-8")
                            + "".join("\n\ndef extra_%d():\n    return %d\n" % (i, i)
                                      for i in range(4)), encoding="utf-8")
            r = scoring.score_cell(t, ws, "")
            self.assertTrue(any(x.startswith("added_loc:") for x in r["reasons"]), r)

    def test_hidden_tests_leave_no_trace_in_the_workspace(self):
        t = _task(_dev(), "pony_clamp")
        with _Workspace(t) as ws:
            packlib.apply_solution(ws, t["reference_solution"])
            before = packlib.snapshot(ws)
            names_before = sorted(os.listdir(ws))
            self.assertTrue(scoring.score_cell(t, ws, "")["solved"])
            self.assertEqual(packlib.snapshot(ws), before)
            self.assertEqual(sorted(os.listdir(ws)), names_before)

    def test_hidden_cases_differ_from_the_visible_fixture(self):
        """A solution hard-coded to the visible example fails every code task."""
        for t in _dev()["tasks"]:
            if t["stratum"] == "prose_report" or t["id"].startswith("long_"):
                continue
            bad = {b["id"]: b for b in t["bad_solutions"]}
            self.assertIn("hardcoded", bad, t["id"])

    def test_swebench_gate_without_grader(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(scoring.SWEBENCH_ENV, None)
            ok, reason = scoring.swebench_gate({"instance_id": "x__y-1"}, ".")
        self.assertFalse(ok)
        self.assertEqual(reason, "swebench_grader_unavailable")

    def test_score_cli(self):
        t = _task(_dev(), "pony_clamp")
        with _Workspace(t) as ws:
            rc, out, _ = call(scoring.main, ["--pack", "dev", "--task", "pony_clamp",
                                             "--workspace", ws])
            self.assertEqual(rc, 1)
            self.assertIn("hidden_test_failed", out)
            packlib.apply_solution(ws, t["reference_solution"])
            rc, out, _ = call(scoring.main, ["--pack", "dev", "--task", "pony_clamp",
                                             "--workspace", ws, "--json"])
            self.assertEqual(rc, 0, out)
            self.assertTrue(json.loads(out)["solved"])


class HostMessageTest(unittest.TestCase):

    def test_claude_code_returned_message(self):
        with tempfile.TemporaryDirectory() as cell:
            stdout = (b'{"type":"assistant"}\n'
                      b'{"type":"result","subtype":"success","result":"final words"}\n')
            self.assertEqual(claude_code.returned_message(cell, stdout), "final words")
            claude_code.mock_output(cell, "s1", "m", 1, 1, 0)
            self.assertEqual(claude_code.returned_message(cell, b""), "done")

    def test_codex_returned_message(self):
        with tempfile.TemporaryDirectory() as cell:
            stdout = b'{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n'
            self.assertEqual(codex.returned_message(cell, stdout), "hi")
            pathlib.Path(cell, "CODEX_FINAL.md").write_text("last", encoding="utf-8")
            self.assertEqual(codex.returned_message(cell, stdout), "last")

    def test_runner_score_quality_writes_score(self):
        t = _task(_dev(), "prose_api")
        with _Workspace(t) as ws, tempfile.TemporaryDirectory() as cell:
            stdout = json.dumps({"type": "result",
                                 "result": t["reference_solution"]["message"]}).encode()
            q = runner.score_quality(claude_code, t, ws, cell, stdout)
            self.assertTrue(q["solved"], q)
            self.assertEqual(q["source"], "bench/score")
            saved = json.loads(pathlib.Path(cell, "score.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["solved"])
            self.assertEqual(pathlib.Path(cell, "returned_message.md").read_text(
                encoding="utf-8"), t["reference_solution"]["message"])

    def test_prompt_asks_for_the_last_message(self):
        p = runner.render_prompt({"id": "x", "prompt": "do it"})
        self.assertIn("do it", p)
        self.assertNotIn("FINAL_RESPONSE.md", p)


class CeilingTest(unittest.TestCase):

    def test_ceiling_rule(self):
        self.assertEqual(scoring.ceiling_status(0.96), "at_ceiling")
        self.assertEqual(scoring.ceiling_status(0.95), "ok")
        self.assertEqual(scoring.ceiling_status(0.60), "ok")
        self.assertEqual(scoring.ceiling_status(0.59), "too_hard")

    def test_ceiling(self):
        """Normal arm's dev-pack pass rate at k=3 (P2-7 pilot) is within [0.60, 0.95]."""
        path = os.environ.get(PILOT_ENV)
        if not path or not os.path.isfile(path):
            self.skipTest("not executed: needs the P2-7 pilot report (set %s); no pilot "
                          "has run" % PILOT_ENV)
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
        cells = [r for r in rows if r.get("kind") == "attempt" and r.get("terminal")
                 and r.get("arm") == "normal"]
        self.assertTrue(cells)
        rate = sum(1 for r in cells if r.get("solved")) / float(len(cells))
        self.assertEqual(scoring.ceiling_status(rate), "ok", "pass rate %.3f" % rate)


if __name__ == "__main__":
    unittest.main()
