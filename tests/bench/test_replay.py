"""Zero-cost replay ceiling (P2-6): bench/replay.py.

Offline only: synthetic transcripts with known outputs, re-reads and prices,
plus the frozen h2h corpus in bench/_cleanroom (read, never written).
"""
from __future__ import annotations

import json
import os
import pathlib
import random
import tempfile
import unittest

from ._benchsupport import BENCH

import replay  # noqa: E402
from tokenme import hostcaps  # noqa: E402

CHARS = lambda text: (len(text or ""), "chars")  # noqa: E731  deterministic counter
TABLE = [{"model": "test-model", "effective_date": "2000-01-01", "source_url": "test",
          "input": 3.0, "cached_input": 0.3, "cache_write_5m": 3.75, "cache_write_1h": 6.0,
          "output": 15.0, "verification": "test row"}]


class MapAdapter:
    """Compresses by a fixed table: output text -> replacement."""
    name, sha256 = "map", None

    def __init__(self, table):
        self.table, self.calls = table, []

    def compress(self, text, command, exit_code):
        self.calls.append((command, exit_code))
        return self.table.get(text, text)

    def close(self):
        pass


def _assistant(mid, tool=None, usage=None):
    content = [{"type": "text", "text": "ok"}]
    if tool:
        content = [{"type": "tool_use", "id": tool[0], "name": "Bash",
                    "input": {"command": tool[1]}}]
    return {"type": "assistant", "uuid": "u-" + mid, "requestId": "req_" + mid,
            "timestamp": "2026-11-07T00:00:00.000Z", "sessionId": "s", "isSidechain": False,
            "message": {"id": mid, "type": "message", "role": "assistant",
                        "model": "test-model", "content": content,
                        "usage": usage or {"input_tokens": 1000, "output_tokens": 100,
                                           "cache_creation_input_tokens": 0,
                                           "cache_read_input_tokens": 0}}}


def _result(tid, text, error=False):
    return {"type": "user", "uuid": "r-" + tid, "sessionId": "s", "isSidechain": False,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": text,
                 "is_error": error}]}}


def _write(tmp, records, name="transcript.jsonl"):
    path = pathlib.Path(tmp) / name
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return str(path)


OUT1, OUT2 = "a" * 1000, "c" * 500
FAIL = "Exit code 1\n" + "F" * 300


class ReplayMathTest(unittest.TestCase):

    def test_replay_math(self):
        """Known outputs, re-reads and prices -> the hand-computed ceiling."""
        recs = [_assistant("m1", ("t1", "pytest -q || true")), _result("t1", OUT1),
                _assistant("m2", ("t2", "git status")), _result("t2", OUT2),
                _assistant("m3", ("t3", "pytest -q")), _result("t3", FAIL, error=True),
                _assistant("m4")]
        adapter = MapAdapter({OUT1: "b" * 400, FAIL: "x"})
        with tempfile.TemporaryDirectory() as d:
            s = replay.replay_session(_write(d, recs), "claude-code", "noisy_tool",
                                      None, adapter, "2026-11-07", CHARS, TABLE)
        items = s["items"]
        self.assertEqual([i["reads"] for i in items], [3, 2, 1])
        self.assertEqual([i["reason"] for i in items], ["reachable", "reachable",
                                                        "failure_event"])
        self.assertEqual([i["saved_tokens"] for i in items], [600, 0, 0])
        # masked exit -> compressed in failure mode (exit code unknown)
        self.assertEqual(adapter.calls[0], ("pytest -q || true", None))
        self.assertEqual(len(adapter.calls), 2)          # never on the failure event
        cost = 4 * (1000 * 3.0 + 100 * 15.0) / 1e6
        self.assertAlmostEqual(s["cost_usd"], cost, delta=1e-12)
        saved_usd = 600 * (3.75 + 2 * 0.3) / 1e6
        c = replay.ceiling([s])
        self.assertAlmostEqual(c["all"]["ceiling"], saved_usd / cost, delta=1e-9)
        self.assertAlmostEqual(c["noisy_tool"]["ceiling"], saved_usd / cost, delta=1e-9)
        self.assertAlmostEqual(c["all"]["reachable_saving_pct"], 100.0 * 600 / 1500,
                               delta=1e-9)

    def test_compaction_resets_reads(self):
        recs = [_assistant("m1", ("t1", "git status")), _result("t1", OUT2),
                _assistant("m2"),
                {"type": "system", "subtype": "compact_boundary", "uuid": "b"},
                _assistant("m3"), _assistant("m4")]
        items = replay.parse_claude("".join(json.dumps(r) + "\n" for r in recs).encode())
        self.assertEqual(items[0]["reads"], 1)

    def test_price_weight(self):
        self.assertEqual(replay.price_weight(0, 3.75, 0.3), 0.0)
        self.assertAlmostEqual(replay.price_weight(4, 3.75, 0.3), (3.75 + 0.9) / 1e6)


class ReachabilityTest(unittest.TestCase):

    def cls(self, command, code, output="out\n" * 10, tool="Bash", host="claude-code"):
        return replay.classify({"tool": tool, "command": command, "exit_code": code,
                                "output": output}, host)

    def test_reachability(self):
        """exit-1 excluded, masked exit included in failure mode, above-cap
        outputs use the capped counterfactual."""
        c = self.cls("pytest -q", 1)
        self.assertFalse(c["reachable"])
        self.assertEqual((c["reason"], c["event"]), ("failure_event", hostcaps.FAILURE_EVENT))
        c = self.cls("pytest -q | tail -5", 0)
        self.assertTrue(c["reachable"] and c["masked"])
        self.assertEqual(c["mode"], "failure")
        c = self.cls("pytest -q", 0)
        self.assertEqual((c["reachable"], c["mode"]), (True, "success"))
        big = "line of log output\n" * 3000
        c = self.cls("tail -n 5000 app.log", 0, big)
        self.assertEqual(c["reason"], "above_inline_cap")
        self.assertEqual(c["visible"], big[:hostcaps.PREVIEW_CHARS])
        f = self.cls("make", 2, big)
        self.assertEqual(len(f["visible"]), hostcaps.FAILURE_EXCERPT_CHARS)

    def test_other_classes(self):
        self.assertTrue(self.cls("grep -rn foo .", 1)["reachable"])   # benign exit 1
        self.assertEqual(self.cls("cat src/app.py", 0)["reason"], "read")
        self.assertEqual(self.cls("x", 0, tool="Read")["reason"], "not_shell")
        self.assertEqual(self.cls("git log", 0, host="codex")["reason"],
                         "host_cannot_substitute")
        self.assertEqual(self.cls("ls", 0, output="  \n")["reason"], "empty")

    def test_above_cap_counts_only_vs_preview(self):
        big = "x" * (hostcaps.INLINE_CAP_CHARS + 10)
        item = {"tool": "Bash", "command": "tail -n 9999 a.log", "exit_code": 0,
                "output": big}
        shrunk = MapAdapter({big: "y" * 100})
        s = replay.score_item(item, "claude-code", shrunk, CHARS)
        self.assertEqual(s["visible_tokens"], hostcaps.PREVIEW_CHARS)
        self.assertEqual(s["saved_tokens"], hostcaps.PREVIEW_CHARS - 100)
        grown = MapAdapter({big: "y" * (hostcaps.PREVIEW_CHARS + 500)})
        s = replay.score_item(item, "claude-code", grown, CHARS)
        self.assertEqual(s["saved_tokens"], 0)       # never worse than the host preview


class MonotoneTest(unittest.TestCase):

    def test_monotone(self):
        """Removing a compressible item never increases the ceiling."""
        rng = random.Random(5)
        for trial in range(200):
            items = []
            for i in range(rng.randint(1, 8)):
                vis = rng.randint(1, 5000)
                saved = rng.randint(0, vis) if rng.random() < 0.6 else 0
                items.append({"visible_tokens": vis, "saved_tokens": saved,
                              "reachable": saved > 0 or rng.random() < 0.5,
                              "reason": "reachable", "event": hostcaps.SUCCESS_EVENT,
                              "command": "c%d" % i, "output_sha": str(i),
                              "reads": rng.randint(0, 20), "first_price": 3.75,
                              "cached_price": 0.3})
            sess = {"stratum": "s", "cost_usd": rng.uniform(0.01, 2.0), "items": items}
            full = replay.ceiling([sess])["all"]["ceiling"]
            for j, it in enumerate(items):
                if it["saved_tokens"] <= 0:
                    continue
                cut = dict(sess, items=items[:j] + items[j + 1:])
                with self.subTest(trial=trial, item=j):
                    self.assertLessEqual(replay.ceiling([cut])["all"]["ceiling"], full + 1e-15)


class RepeatAndStreakTest(unittest.TestCase):

    def test_repeat_share_and_streaks(self):
        def it(cmd, out, fail=False, vis=100):
            return {"visible_tokens": vis, "saved_tokens": 0, "reachable": False,
                    "reason": "x", "event": hostcaps.FAILURE_EVENT if fail else
                    hostcaps.SUCCESS_EVENT, "command": cmd, "output_sha": out, "reads": 1}
        s1 = {"stratum": "a", "cost_usd": 1.0,
              "items": [it("pytest", "o1", True), it("pytest", "o1", True), it("ls", "o2")]}
        s2 = {"stratum": "a", "cost_usd": 1.0, "items": [it("ls", "o2"), it("git", "o3")]}
        c = replay.ceiling([s1, s2])["all"]
        self.assertAlmostEqual(c["repeat_share"], 100 / 500.0)
        self.assertEqual(c["streak_sessions"], 1)
        self.assertAlmostEqual(c["streak_session_share"], 0.5)


class CodexParseTest(unittest.TestCase):

    def test_codex_items_and_reads(self):
        lines = [{"type": "thread.started", "thread_id": "x"},
                 {"type": "item.completed", "item": {"id": "i0", "type": "agent_message",
                                                     "text": "look"}},
                 {"type": "item.completed", "item": {
                     "id": "i1", "type": "command_execution", "command": "git status",
                     "aggregated_output": "clean\n", "exit_code": 0}},
                 {"type": "item.completed", "item": {
                     "id": "i2", "type": "command_execution", "command": "pytest",
                     "aggregated_output": "1 failed\n", "exit_code": 1}},
                 {"type": "item.completed", "item": {"id": "i3", "type": "agent_message",
                                                     "text": "done"}},
                 {"type": "turn.completed", "usage": {"input_tokens": 10,
                                                      "cached_input_tokens": 0,
                                                      "output_tokens": 5}}]
        raw = "".join(json.dumps(x) + "\n" for x in lines).encode()
        items = replay.parse_codex(raw)
        self.assertEqual([(i["command"], i["exit_code"], i["reads"]) for i in items],
                         [("git status", 0, 2), ("pytest", 1, 1)])


class H2HCorpusTest(unittest.TestCase):

    def test_h2h_reachable_subset(self):
        """The plan's 25.4% reproduces only with the synthesis selection; the
        spec rule (shell, success or masked, not a read, inline) gives 35.70%
        on the 7 items whose corpus files exist (see bench/REPLAY_CEILING.md)."""
        out = replay.h2h_check(live=False)
        syn = out["synthesis_selection"]
        self.assertEqual(syn["items"], 10)
        self.assertEqual(syn["raw_tokens"], 21700)
        self.assertLessEqual(abs(syn["saving_pct"] - 25.4), 0.1)
        spec = out["spec_rule"]
        self.assertEqual(spec["ids"], ["cargo_test_pass", "git_diff_ts", "git_log_stat",
                                       "git_status", "ls_listing", "pytest_fail_masked",
                                       "rg_search"])
        self.assertAlmostEqual(spec["saving_pct"], 35.7, delta=0.05)
        self.assertAlmostEqual(out["all_items"]["saving_pct"], 38.54, delta=0.01)
        rows = {r["id"]: r for r in out["rows"]}
        self.assertFalse(rows["pip_list_json"]["corpus_file"])
        self.assertEqual(rows["python_traceback"]["reason"], "failure_event")

    def test_h2h_live_matches_recorded(self):
        """Through the prototype adapter: equal to results_final.json when the
        o200k BPE is cached (the recorded run used tiktoken o200k)."""
        from tokenme import estimate
        estimate.quiet_notice()
        if estimate.count("hello world")[1] != "tiktoken:o200k_base":
            self.skipTest("o200k BPE not cached: live counts are '~est', not comparable")
        before = sorted(p.relative_to(BENCH) for p in (BENCH / "_cleanroom").rglob("*"))
        out = replay.h2h_check(live=True)
        after = sorted(p.relative_to(BENCH) for p in (BENCH / "_cleanroom").rglob("*"))
        self.assertEqual(before, after)               # nothing written into _cleanroom
        self.assertEqual(out["spec_rule_live"]["saved_tokens"],
                         out["spec_rule"]["saved_tokens"])
        self.assertEqual(out["spec_rule_live"]["raw_tokens"], out["spec_rule"]["raw_tokens"])


class ReportTest(unittest.TestCase):

    def test_run_and_render_decision_not_evaluable(self):
        recs = [_assistant("m1", ("t1", "pytest -q || true")), _result("t1", OUT1),
                _assistant("m2")]
        with tempfile.TemporaryDirectory() as d:
            cell = pathlib.Path(d) / "cells" / "r1-t-a" / "attempt-1"
            cell.mkdir(parents=True)
            _write(cell, recs)
            (cell / "result.json").write_text(json.dumps(
                {"host": "claude-code", "task": "t", "stratum": "noisy_tool",
                 "model": "test-model"}), encoding="utf-8")
            rep = replay.run([d], adapter=MapAdapter({OUT1: "b" * 10}))
        self.assertEqual(rep["hosts"]["claude-code"]["sessions"], 1)
        self.assertEqual(rep["decision"]["cc_compress"], "undecided")
        md = replay.render_md(rep, ["x"])
        self.assertIn("not evaluable: 1 Claude Code pilot/dev transcript(s)", md)


if __name__ == "__main__":
    unittest.main()
