"""P1-4: host-telemetry ledgers (Claude Code transcripts and Codex JSONL).

Fixtures: tests/fixtures/transcripts/ (synthetic transcripts in the observed
Claude Code shape; values made up, totals hand-computed below) and
tests/fixtures/codex/ (20 anonymised usage streams from the owner-machine
run runs_v4_luna_2: event types and usage only). Every TOKENME_HOME/HOME is a
temp dir. Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import pathlib
import random
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _support import regression, run_cli  # noqa: E402

TRANSCRIPTS = ROOT / "tests" / "fixtures" / "transcripts"
CODEX = ROOT / "tests" / "fixtures" / "codex"
CLAIMS = ROOT / "benchmark" / "evidence" / "claims_audit.json"

# hand-computed from tests/fixtures/transcripts/dedup.jsonl
DEDUP_TOTALS = {"input_tokens": 15, "cache_creation_5m_input_tokens": 500,
                "cache_creation_1h_input_tokens": 800,
                "cache_read_input_tokens": 12000, "output_tokens": 185}


def _bytes(name):
    return (TRANSCRIPTS / name).read_bytes()


def _fields(d):
    return {k: d[k] for k in DEDUP_TOTALS}


class TestClaudeParser(unittest.TestCase):
    def test_claude_dedup(self):
        from tokenme import provider
        led = provider.parse_claude_transcript_ledger(_bytes("dedup.jsonl"))
        self.assertEqual(_fields(led["totals"]), DEDUP_TOTALS)
        self.assertEqual(led["messages"], 3)
        self.assertEqual(led["entries"], 5)
        self.assertEqual(led["duplicate_entries"], 2)
        # the sidechain message is split out under subagent totals
        self.assertEqual(led["subagent"]["messages"], 1)
        self.assertEqual(_fields(led["subagent"]),
                         {"input_tokens": 10, "cache_creation_5m_input_tokens": 300,
                          "cache_creation_1h_input_tokens": 0,
                          "cache_read_input_tokens": 0, "output_tokens": 25})
        self.assertEqual(led["main"]["messages"], 2)
        self.assertEqual(led["main"]["output_tokens"], 160)
        # streamed lines: output_tokens grows, the final (max) value counts once
        self.assertEqual(led["by_model"]["claude-opus-5-5"]["output_tokens"], 120)
        self.assertEqual(sorted(led["by_model"]),
                         ["claude-haiku-4-5", "claude-opus-5-5", "claude-sonnet-5-5"])
        self.assertEqual(led["totals"]["thinking_tokens"], 10)
        self.assertEqual(led["ledger"]["basis"], "raw_provider")
        self.assertEqual(led["ledger"]["consistency"], "ok")
        # tool output mentioning "usage" in a user line is never counted
        self.assertEqual(led["totals"]["total_tokens"], 13500)
        # codex-compatible flat view: input includes cache reads and writes
        self.assertEqual(led["input_tokens"], 15 + 500 + 800 + 12000)
        self.assertEqual(led["cached_input_tokens"], 12000)
        self.assertEqual(led["cache_write_input_tokens"], 1300)
        self.assertEqual(led["turns"], 3)

    def test_subagent_files_are_sidechain(self):
        from tokenme import cli
        led = cli._ledger_for_transcript(str(TRANSCRIPTS / "session_sub.jsonl"))
        self.assertEqual(led["messages"], 2)
        self.assertEqual(led["subagent"]["messages"], 1)
        self.assertEqual(led["subagent"]["output_tokens"], 70)
        self.assertEqual(led["main"]["cache_creation_1h_input_tokens"], 1000)

    def test_bom_utf16(self):
        from tokenme import provider
        text = _bytes("dedup.jsonl").decode("utf-8")
        ref = provider.parse_claude_transcript_ledger(text.encode("utf-8"))
        for data in (b"\xef\xbb\xbf" + text.encode("utf-8"),
                     b"\xff\xfe" + text.encode("utf-16-le"),
                     text.replace("\n", "\r\n").encode("utf-8"),
                     text):
            got = provider.parse_claude_transcript_ledger(data)
            self.assertEqual(got["totals"], ref["totals"])
            self.assertEqual(got["by_model"], ref["by_model"])

    def test_truncated_final_line_is_ledgered(self):
        from tokenme import provider
        led = provider.parse_claude_transcript_ledger(_bytes("truncated.jsonl"))
        self.assertEqual(_fields(led["totals"]), DEDUP_TOTALS)
        self.assertTrue(led["truncated_final_line"])
        self.assertEqual(led["malformed_lines"], 0)
        self.assertTrue(any("truncated" in w for w in led["ledger"]["warnings"]))

    def test_malformed_middle_line_is_counted(self):
        from tokenme import provider
        data = _bytes("dedup.jsonl").replace(b'"id": "msg_B"', b'"id": "msg_B"}}}', 1)
        led = provider.parse_claude_transcript_ledger(data)
        self.assertEqual(led["malformed_lines"], 1)
        self.assertEqual(led["messages"], 2)

    def test_legacy_without_ttl_split(self):
        from tokenme import provider
        led = provider.parse_claude_transcript_ledger(_bytes("legacy_no_split.jsonl"))
        self.assertEqual(led["totals"]["cache_creation_5m_input_tokens"], 400)
        self.assertIn("cache_creation TTL split unknown (counted as 5m)", led["ledger"]["flags"])
        self.assertEqual(led["ledger"]["consistency"], "ok")

    def test_inconsistent_usage_is_flagged(self):
        from tokenme import provider
        led = provider.parse_claude_transcript_ledger(_bytes("inconsistent.jsonl"))
        self.assertEqual(led["ledger"]["consistency"], "inconsistent")
        self.assertIn("thinking_tokens > output_tokens", led["ledger"]["flags"])

    def test_no_usage_is_unknown_not_zero(self):
        from tokenme import provider
        for data in (b"", b'{"type":"user","message":{"role":"user"}}\n', b"not json\n"):
            led = provider.parse_claude_transcript_ledger(data)
            self.assertEqual(led["ledger"]["basis"], "unknown")
            self.assertEqual(sorted(led["ledger"]["unknown"]), sorted(provider.CLAUDE_FIELDS))
        led = provider.parse_claude_transcript_ledger(b'{"type":"user"}\n')
        self.assertTrue(led["ledger"]["warnings"])

    def test_unknown_usage_keys_are_ledgered(self):
        from tokenme import provider
        line = {"type": "assistant", "message": {"id": "m1", "model": "x", "usage": {
            "input_tokens": 1, "cache_read_input_tokens": 0, "output_tokens": 1,
            "cache_creation_input_tokens": 0, "new_counter": 5,
            "cache_creation": {"ephemeral_5m_input_tokens": 0,
                               "ephemeral_1h_input_tokens": 0}}}}
        led = provider.parse_claude_transcript_ledger(json.dumps(line))
        self.assertEqual(led["ledger"]["unknown_usage_keys"], ["new_counter"])

    def test_detect_format(self):
        from tokenme import provider
        self.assertEqual(provider.detect_format(_bytes("dedup.jsonl")), "claude-jsonl")
        self.assertEqual(provider.detect_format(
            (CODEX / "baseline__prose_api.jsonl").read_bytes()), "codex-jsonl")
        self.assertEqual(provider.detect_format("[1]\n"), "unknown")


class TestMatchesPrintJson(unittest.TestCase):
    """20 reference sessions captured once with the pinned Claude Code.

    Needs paid `claude -p --output-format json` runs: the folder holds only a
    README until the owner captures them, so this skips. Not executed.
    """

    def test_matches_print_json(self):
        from tokenme import cli
        ref = TRANSCRIPTS / "reference"
        pairs = sorted(p for p in ref.glob("*.print.json"))
        if not pairs:
            self.skipTest("no reference sessions captured (needs paid runs)")
        for pj in pairs:
            with self.subTest(pj.name):
                usage = json.loads(pj.read_text(encoding="utf-8"))["usage"]
                led = cli._ledger_for_transcript(str(pj).replace(".print.json", ".jsonl"))
                cc = usage.get("cache_creation") or {}
                self.assertEqual(led["totals"]["input_tokens"], usage["input_tokens"])
                self.assertEqual(led["totals"]["cache_read_input_tokens"],
                                 usage["cache_read_input_tokens"])
                self.assertEqual(led["totals"]["output_tokens"], usage["output_tokens"])
                self.assertEqual(led["totals"]["cache_creation_5m_input_tokens"],
                                 cc.get("ephemeral_5m_input_tokens"))
                self.assertEqual(led["totals"]["cache_creation_1h_input_tokens"],
                                 cc.get("ephemeral_1h_input_tokens"))
        self.assertGreaterEqual(len(pairs), 20)


class _HomeCase(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-ledger-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        keys = ("TOKENME_HOME", "TOKENME_SESSION", "CLAUDE_CODE_SESSION_ID",
                "CLAUDE_SESSION_ID", "TERM_SESSION_ID", "TOKENME_NO_LEDGER")
        saved = {k: os.environ.get(k) for k in keys}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        for k in keys:
            os.environ.pop(k, None)
        os.environ["TOKENME_HOME"] = str(self.base / "home")

    def stop(self, sid, path):
        from tokenme.hooks import entry
        with contextlib.redirect_stdout(io.StringIO()) as out:
            entry.handle({"hook_event_name": "Stop", "session_id": sid,
                          "transcript_path": str(path),
                          "last_assistant_message": "done"})
        self.assertEqual(out.getvalue(), "")


class TestIncremental(_HomeCase):
    def test_incremental(self):
        """Stop twice on a growing transcript == one full parse."""
        from tokenme import provider, tracker
        full = _bytes("dedup.jsonl")
        path = self.base / "s.jsonl"
        cut = full.index(b"\n", len(full) // 2) - 7          # mid-line on purpose
        path.write_bytes(full[:cut])
        self.stop("inc", path)
        with open(str(path), "ab") as f:
            f.write(full[cut:])
        self.stop("inc", path)
        got = provider.claude_ledger_from_state(tracker.load_ledger_state("inc"))
        ref = provider.parse_claude_transcript_ledger(full)
        self.assertEqual(got["totals"], ref["totals"])
        self.assertEqual(got["subagent"], ref["subagent"])
        self.assertEqual(got["entries"], ref["entries"])
        # a third Stop with nothing new changes nothing
        self.stop("inc", path)
        again = provider.claude_ledger_from_state(tracker.load_ledger_state("inc"))
        self.assertEqual(again["totals"], ref["totals"])

    def test_incremental_random_cuts_and_subagents(self):
        from tokenme import provider
        main = _bytes("dedup.jsonl")
        sub = (TRANSCRIPTS / "session_sub" / "subagents" / "agent-a1.jsonl").read_bytes()
        ref = provider.parse_claude_transcript_ledger(
            main, subagent_files=[("subagents/agent-a1.jsonl", sub)])
        rng = random.Random(5)
        for trial in range(15):
            d = self.base / ("t%d" % trial)
            (d / "s" / "subagents").mkdir(parents=True)
            path, spath = d / "s.jsonl", d / "s" / "subagents" / "agent-a1.jsonl"
            cuts = sorted(rng.sample(range(1, len(main)), 3)) + [len(main)]
            state = provider.new_claude_state()
            prev = 0
            for i, c in enumerate(cuts):
                with open(str(path), "ab") as f:
                    f.write(main[prev:c])
                prev = c
                if i == 1:
                    spath.write_bytes(sub)
                provider.ingest_claude_transcript(state, str(path))
                state = json.loads(json.dumps(state))       # survives storage
            got = provider.claude_ledger_from_state(state)
            self.assertEqual(got["totals"], ref["totals"], trial)
            self.assertEqual(got["subagent"], ref["subagent"], trial)

    def test_rewritten_transcript_resets(self):
        from tokenme import provider
        path = self.base / "r.jsonl"
        path.write_bytes(_bytes("dedup.jsonl"))
        state = provider.ingest_claude_transcript(provider.new_claude_state(), str(path))
        path.write_bytes(_bytes("legacy_no_split.jsonl"))
        provider.ingest_claude_transcript(state, str(path))
        got = provider.claude_ledger_from_state(state)
        self.assertEqual(got["messages"], 1)
        self.assertEqual(got["totals"]["output_tokens"], 10)

    def test_oversized_line_does_not_stall_ingest(self):
        from tokenme import provider
        usage = {"type": "assistant", "message": {
            "id": "m1", "role": "assistant", "model": "claude-x",
            "usage": {"input_tokens": 5, "output_tokens": 3}}}
        usage_line = json.dumps(usage).encode() + b"\n"
        cap = len(usage_line) + 20
        path = self.base / "big.jsonl"
        path.write_bytes(json.dumps({"type": "user", "message": {"content": "x" * cap * 2}})
                         .encode() + b"\n" + usage_line)
        state = provider.new_claude_state()
        for _ in range(3):
            provider.ingest_claude_transcript(state, str(path), cap=cap)
        got = provider.claude_ledger_from_state(state)
        self.assertEqual(got["messages"], 1)
        self.assertEqual(got["totals"]["output_tokens"], 3)
        self.assertEqual(got["ledger"]["oversized_lines"], 1)
        self.assertTrue(any("ingest cap" in w for w in got["ledger"]["warnings"]))
        self.assertEqual(state["files"]["main"]["offset"], path.stat().st_size)

    def test_oversized_unterminated_line_waits(self):
        from tokenme import provider
        path = self.base / "open.jsonl"
        path.write_bytes(b"{" + b"x" * 300)              # host still writing
        state = provider.new_claude_state()
        provider.ingest_claude_transcript(state, str(path), cap=100)
        self.assertEqual(state["files"]["main"]["offset"], 0)

    def test_two_transcripts_one_session_combine(self):
        from tokenme import provider

        def line(mid, n):
            return json.dumps({"type": "assistant", "message": {
                "id": mid, "role": "assistant", "model": "claude-x",
                "usage": {"input_tokens": n, "output_tokens": 1}}}).encode() + b"\n"
        a, b = self.base / "a.jsonl", self.base / "b.jsonl"
        a.write_bytes(line("ma", 100))
        b.write_bytes(line("mb", 7))
        state = provider.new_claude_state()
        provider.ingest_claude_transcript(state, str(a))
        provider.ingest_claude_transcript(state, str(b))
        state = json.loads(json.dumps(state))            # survives storage
        with open(str(a), "ab") as f:
            f.write(line("ma2", 10))
        provider.ingest_claude_transcript(state, str(a))
        provider.ingest_claude_transcript(state, str(b))  # nothing new
        got = provider.claude_ledger_from_state(state)
        self.assertEqual(got["anthropic_input_tokens"], 117)
        self.assertEqual(got["messages"], 3)
        self.assertEqual(got["ledger"]["sources"], 2)
        self.assertTrue(any("share this session id" in w
                            for w in got["ledger"]["warnings"]))

    def test_utf16_transcript_incremental(self):
        from tokenme import provider
        text = _bytes("dedup.jsonl").decode("utf-8")
        path = self.base / "u.jsonl"
        path.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
        state = provider.ingest_claude_transcript(provider.new_claude_state(), str(path))
        provider.ingest_claude_transcript(state, str(path))
        got = provider.claude_ledger_from_state(state)
        self.assertEqual(_fields(got["totals"]), DEDUP_TOTALS)

    def test_no_ledger_switch_and_non_jsonl_path(self):
        from tokenme import tracker
        path = self.base / "s.jsonl"
        path.write_bytes(_bytes("dedup.jsonl"))
        os.environ["TOKENME_NO_LEDGER"] = "1"
        self.stop("off", path)
        self.assertIsNone(tracker.load_ledger_state("off"))
        del os.environ["TOKENME_NO_LEDGER"]
        other = self.base / "s.txt"
        other.write_bytes(_bytes("dedup.jsonl"))
        self.stop("txt", other)
        self.assertIsNone(tracker.load_ledger_state("txt"))
        self.assertEqual(tracker.list_ledgers(), [])

    def test_ledger_and_report_cli(self):
        from tokenme import cli
        path = self.base / "s.jsonl"
        path.write_bytes(_bytes("dedup.jsonl"))
        self.stop("cli-sess", path)

        def run(*argv):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = cli.main(list(argv))
            return rc, out.getvalue()

        rc, out = run("ledger", "--session", "cli-sess", "--json", "--cost")
        self.assertIn(rc, (0, None))
        doc = json.loads(out)["cli-sess"]
        self.assertEqual(_fields(doc["totals"]), DEDUP_TOTALS)
        self.assertAlmostEqual(doc["cost"]["usd"], 0.012426, places=6)
        rc, out = run("ledger", "--since", "1d")
        self.assertIn("cli-sess", out)
        self.assertIn("never a TokenMe saving", out)
        rc, out = run("report")
        self.assertIn("host-observed usage (provider:claude-transcript", out)
        rc, out = run("report", "--json")
        self.assertIn("cli-sess", json.loads(out)["host_usage"])
        # report keeps provider usage out of the transform totals
        self.assertIsNone(json.loads(out)["total"]["provider_usage"])


class TestCodexLedger(unittest.TestCase):
    def test_codex_rollout_totals(self):
        from tokenme import provider
        expected = json.loads((CODEX / "expected.json").read_text(encoding="utf-8"))["files"]
        self.assertEqual(len(expected), 20)
        arms: dict = {}
        for name, exp in sorted(expected.items()):
            with self.subTest(name):
                led = provider.parse_codex_jsonl_ledger((CODEX / name).read_bytes())
                for f in provider.USAGE_FIELDS:
                    self.assertEqual(led[f], exp[f], f)
                self.assertEqual(led["turns"], exp["turns"])
                self.assertEqual(led["ledger"]["consistency"], "ok")
                a = arms.setdefault(exp["arm"], dict.fromkeys(("input", "cached", "out", "r"), 0))
                a["input"] += led["input_tokens"]
                a["cached"] += led["cached_input_tokens"]
                a["out"] += led["output_tokens"]
                a["r"] += led["reasoning_output_tokens"]
        # independent cross-check: the audit's census of the same run
        census = json.loads(CLAIMS.read_text(encoding="utf-8"))["runs"]["runs_v4_luna_2"]["arms"]
        for arm, a in arms.items():
            c = census[arm]
            self.assertEqual((a["input"], a["cached"], a["out"], a["r"]),
                             (c["input"], c["cached_input"], c["output"], c["reasoning"]), arm)

    def test_cached_greater_than_input_is_inconsistent(self):
        from tokenme import provider
        line = json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 100, "cached_input_tokens": 400, "cache_write_input_tokens": 0,
            "output_tokens": 10, "reasoning_output_tokens": 20}})
        led = provider.parse_codex_jsonl_ledger(line)
        self.assertEqual(led["ledger"]["consistency"], "inconsistent")
        self.assertEqual(led["ledger"]["flags"],
                         ["cached_input_tokens > input_tokens",
                          "reasoning_output_tokens > output_tokens"])

    def test_codex_hook_usage(self):
        from tokenme import provider
        u = provider.codex_hook_usage({"input_tokens": 0, "output_tokens": 0})
        self.assertEqual(u["source"], "provider:codex-hook")
        self.assertEqual(u["ledger"]["basis"], "partial")
        self.assertIsNone(provider.codex_hook_usage("nope"))


class TestCliSubprocess(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-ledger-cli-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    @regression("TM-28")
    def test_tm28_claude_transcript_is_not_zero(self):
        proc = run_cli(["provider-usage", str(TRANSCRIPTS / "dedup.jsonl"),
                        "--format", "claude-jsonl", "--json"], self.base)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(doc["turns"], 3)
        self.assertEqual(doc["output_tokens"], 185)

    @regression("TM-28")
    def test_tm28_cached_above_input_is_flagged(self):
        stream = self.base / "bad.jsonl"
        stream.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 100, "cached_input_tokens": 400, "cache_write_input_tokens": 0,
            "output_tokens": 1, "reasoning_output_tokens": 0}}) + "\n", encoding="utf-8")
        proc = run_cli(["provider-usage", str(stream), "--json"], self.base)
        self.assertEqual(proc.returncode, 0)
        doc = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(doc["ledger"].get("consistency"), "inconsistent")
        self.assertIn(b"inconsistent", proc.stderr)

    def test_ledger_transcript_cost_unknown_model(self):
        proc = run_cli(["ledger", "--transcript", str(TRANSCRIPTS / "unknown_model.jsonl"),
                        "--cost"], self.base)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(b"price-sheet estimate: unknown", proc.stdout)

    def test_ledger_bad_since_and_missing_session(self):
        self.assertEqual(run_cli(["ledger", "--since", "soon"], self.base).returncode, 2)
        self.assertEqual(run_cli(["ledger", "--session", "nope"], self.base).returncode, 2)
        proc = run_cli(["ledger"], self.base)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(b"No host-usage ledgers yet", proc.stdout)
        # read-only: no ledger folder appears
        self.assertFalse((self.base / "tokenme-home" / "ledger").exists())


if __name__ == "__main__":
    unittest.main()
