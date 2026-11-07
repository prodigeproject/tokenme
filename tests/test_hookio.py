"""P1-3: record-only per-tool extractors (tokenme/hookio.py), including the
failure event.

Golden payloads live in tests/fixtures/payloads/ (anonymised shapes; each
file's "_expect" says what one event must look like). The TM-01 regression
tests drive the v0.1.0-compatible hooks/hook_record.py shim as a subprocess
and read the session file as plain JSON, so they reach their assertions on
the old tree too. Every TOKENME_HOME/HOME is a temp dir.
Run: python -m unittest discover -s tests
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
from _support import regression, run_hook  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "payloads"
HOST_FIXTURES = ROOT / "tests" / "fixtures" / "host"


def _load(name):
    with open(str(FIXTURES / name), encoding="utf-8") as f:
        return json.load(f)


def _golden():
    return sorted(p.name for p in FIXTURES.glob("*.json"))


def _strings(value):
    """Every string value (not key) inside a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


class _HomeCase(unittest.TestCase):
    """A private TOKENME_HOME for in-process hook calls."""

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-hookio-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        keys = ("TOKENME_HOME", "TOKENME_SESSION", "CLAUDE_CODE_SESSION_ID",
                "CLAUDE_SESSION_ID", "TERM_SESSION_ID", "TOKENME_DISABLE",
                "TOKENME_NO_LEDGER")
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

    def events(self, sid):
        p = self.base / "home" / "sessions" / (sid + ".jsonl")
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def handle(self, payload):
        from tokenme.hooks import entry
        with contextlib.redirect_stdout(io.StringIO()) as out:
            entry.handle(payload)
        self.assertEqual(out.getvalue(), "")


class TestGoldenPayloads(_HomeCase):
    def test_every_golden_payload_yields_one_event(self):
        names = _golden()
        self.assertGreaterEqual(len(names), 18)
        for name in names:
            with self.subTest(name):
                doc = _load(name)
                exp = doc.pop("_expect")
                doc.pop("_provenance", None)
                doc["session_id"] = "gold-" + name[:-5]
                self.handle(doc)
                ev = self.events(doc["session_id"])
                self.assertEqual(len(ev), 1, ev)
                e = ev[0]
                self.assertEqual(e["kind"], exp["kind"])
                self.assertEqual(e["layer"], exp["layer"])
                self.assertEqual(e["label"], exp["label"])
                self.assertIsNone(e["raw"])
                self.assertNotEqual(e["measurement_status"], "measured")
                meta = e["metadata"]
                self.assertEqual(meta["observed_by"],
                                 "hook:" + doc["hook_event_name"])
                if exp["channels"]:
                    self.assertGreater(e["kept"], 0)
                    self.assertGreater(meta["chars"], 0)
                    self.assertGreater(meta["bytes"], 0)
                    self.assertEqual(sorted(meta["channels"]), sorted(set(exp["channels"])))
                if "status" in exp:
                    self.assertEqual(meta["status"], exp["status"])
                if "non_text" in exp:
                    self.assertEqual(meta["non_text"], exp["non_text"])

    def test_extract_pairs_per_tool(self):
        from tokenme import hookio
        for name in _golden():
            doc = _load(name)
            exp = doc["_expect"]
            if doc["hook_event_name"] != "PostToolUse":
                continue
            with self.subTest(name):
                pairs = hookio.extract(doc["tool_name"], doc.get("tool_input"),
                                       doc.get("tool_response"))
                if exp["kind"] == "unrecognized_shape":
                    self.assertIsNone(pairs)
                else:
                    self.assertEqual([c for c, _ in pairs], exp["channels"])
                    self.assertTrue(all(t for _, t in pairs))

    def test_p1_host_fixtures_are_recorded(self):
        # the P1-1 docs-derived host payloads: success and failure event
        d = HOST_FIXTURES / "claude-code-2.1.123"
        for name, status in (("p1_exit0.json", None), ("p1_exit1.json", "failure_event"),
                             ("p1_or_true.json", None)):
            with self.subTest(name):
                with open(str(d / name), encoding="utf-8") as f:
                    doc = json.load(f)
                doc["session_id"] = "host-" + name[:-5]
                self.handle(doc)
                ev = self.events(doc["session_id"])
                self.assertEqual(len(ev), 1)
                self.assertGreater(ev[0]["kept"], 0)
                self.assertEqual(ev[0]["metadata"].get("status"), status)

    def test_codex_string_tool_response(self):
        with open(str(HOST_FIXTURES / "codex-unpinned" / "p5_post_tool_use.json"),
                  encoding="utf-8") as f:
            doc = json.load(f)
        self.handle(doc)
        ev = self.events("codex-probe")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["metadata"]["channels"], {"output": 2})

    def test_codex_post_model_request_records_provider_usage(self):
        with open(str(HOST_FIXTURES / "codex-unpinned" / "p5_post_model_request.json"),
                  encoding="utf-8") as f:
            doc = json.load(f)
        doc["session_id"] = "codex-usage"
        doc["token_usage"] = {"input_tokens": 120, "cached_input_tokens": 100,
                              "output_tokens": 7, "reasoning_output_tokens": 2}
        self.handle(doc)
        ev = self.events("codex-usage")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["metric"], "provider_total_tokens")
        self.assertEqual(ev[0]["method"], "provider:codex-hook")
        self.assertEqual(ev[0]["kept"], 127)
        self.assertIsNone(ev[0]["raw"])

    def test_pre_tool_use_and_empty_stop_record_nothing(self):
        self.handle({"hook_event_name": "PreToolUse", "session_id": "pre",
                     "tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.handle({"hook_event_name": "Stop", "session_id": "pre",
                     "last_assistant_message": ""})
        self.assertEqual(self.events("pre"), [])


class TestUnrecognizedShape(_HomeCase):
    def test_keys_only_no_values(self):
        doc = _load("unrecognized_shape.json")
        doc.pop("_expect")
        doc["session_id"] = "unknown-shape"
        self.handle(doc)
        ev = self.events("unknown-shape")
        self.assertEqual(len(ev), 1)
        e = ev[0]
        self.assertEqual(e["kind"], "unrecognized_shape")
        self.assertEqual(e["kept"], 0)
        self.assertEqual(e["metadata"]["keys"], ["blob", "lines"])  # unsafe key dropped
        stored = json.dumps(e)
        for value in list(_strings(doc["tool_response"])) + list(_strings(doc["tool_input"])):
            self.assertNotIn(value, stored)
        self.assertNotIn("SECRET", stored)

    def test_report_counts_unrecognized_and_failures(self):
        from tokenme import tracker
        for name in ("unrecognized_shape.json", "failure_event.json"):
            doc = _load(name)
            doc["session_id"] = "counted"
            self.handle(doc)
        agg = tracker.aggregate(tracker.load_session("counted"))
        self.assertEqual(agg["unrecognized_shape_events"], 1)
        self.assertEqual(agg["failure_events"], 1)
        self.assertEqual(agg["measured_events"], 0)


class TestNeverMeasured(_HomeCase):
    """Property: no event from the record-only path is ever 'measured'."""

    def _fuzz(self, rng, n):
        tools = ["Bash", "Read", "Grep", "Glob", "WebFetch", "Write", "Edit",
                 "MultiEdit", "NotebookEdit", "mcp__x__y", "Other", None, 7]
        vals = ["ok", "", None, 3, True, [], {}, ["a", {"type": "text", "text": "t"}],
                {"stdout": "o", "stderr": "e"}, {"file": {"content": "c"}},
                {"filenames": ["a"]}, {"content": [{"type": "image"}]},
                {"result": "r"}, {"mode": "count", "numMatches": 4}]
        events = ["PostToolUse", "PostToolUseFailure", "Stop", "", None, "X"]
        out = []
        for i in range(n):
            out.append({"session_id": "fuzz", "hook_event_name": rng.choice(events),
                        "tool_name": rng.choice(tools),
                        "tool_input": rng.choice(vals + [{"content": "w", "new_string": "n",
                                                          "edits": [{"new_string": "e"}],
                                                          "new_source": "s"}]),
                        "tool_response": rng.choice(vals),
                        "raw_output_length": rng.choice([10 ** 6, 5, None, "9"]),
                        "original_length": 10 ** 6,
                        "error": rng.choice(["boom", None, 4]),
                        "last_assistant_message": rng.choice(["done", "", None])})
        return out

    def test_no_event_is_measured(self):
        from tokenme import tracker
        payloads = [_load(n) for n in _golden()]
        for p in payloads:
            p["session_id"] = "fuzz"
        payloads += self._fuzz(random.Random(20261106), 400)
        for p in payloads:
            self.handle(p)
        ev = tracker.load_session("fuzz")
        self.assertGreater(len(ev), 100)
        self.assertEqual([e for e in ev if e["measurement_status"] == "measured"], [])
        self.assertTrue(all(e["raw"] is None for e in ev))


class TestLegacyHelpers(unittest.TestCase):
    def test_extract_output_joins_channels(self):
        from tokenme.hooks import entry
        self.assertEqual(entry.extract_output(
            {"tool_name": "Bash", "tool_response": {"stdout": "a", "stderr": "b"}}), "a\nb")
        self.assertEqual(entry.extract_output({"tool_name": "Write",
                                               "tool_input": {"content": "x"}}), "")

    def test_extract_response_write_without_text(self):
        from tokenme.hooks import entry
        self.assertEqual(entry.extract_response({"tool_name": "Write", "tool_input": {}}),
                         ("", 2, "write:Write"))


class TestHookWiring(unittest.TestCase):
    def test_default_and_opt_in_entries(self):
        from tokenme import cli
        py = cli.check_interpreter(sys.executable)
        cfg = cli.hook_config("claude-code", "bash", py)["hooks"]
        self.assertNotIn("PostToolUseFailure", cfg)     # unverified on the pinned host
        self.assertIn("WebFetch", cfg["PostToolUse"][0]["matcher"])
        cfg = cli.hook_config("claude-code", "bash", py, failure=True)["hooks"]
        self.assertEqual(cfg["PostToolUseFailure"][0]["matcher"], cli.TOOL_MATCHER)
        self.assertTrue(cfg["PostToolUseFailure"][0]["hooks"][0]["command"]
                        .endswith("entry.py' record || true"))
        cfg = cli.hook_config("codex", "bash", py, usage=True)["hooks"]
        self.assertIn("PostModelRequest", cfg)
        self.assertNotIn("PostModelRequest",
                         cli.hook_config("codex", "bash", py)["hooks"])
        with open(str(ROOT / "hooks" / "hooks.json"), encoding="utf-8") as f:
            plugin = json.load(f)["hooks"]
        self.assertEqual(plugin["PostToolUse"][0]["matcher"], cli.TOOL_MATCHER)


class TestTM01Subprocess(unittest.TestCase):
    """Black-box: the legacy hook script, a sandboxed home, plain JSON reads."""

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-tm01-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def _events(self, sid):
        p = self.base / "tokenme-home" / "sessions" / (sid + ".jsonl")
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x]

    def _run(self, sid, response, tool="Bash"):
        payload = {"hook_event_name": "PostToolUse", "session_id": sid,
                   "tool_name": tool, "tool_input": {"command": "make"},
                   "tool_response": response}
        proc = run_hook("hook_record.py", json.dumps(payload), self.base)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        return self._events(sid)

    @regression("TM-01")
    def test_tm01_stdout_and_stderr_both_recorded(self):
        ev = self._run("tm01-both", {"stdout": "ok", "stderr": "WARNING x",
                                     "interrupted": False, "isImage": False})
        self.assertEqual(len(ev), 1)
        channels = (ev[0].get("metadata") or {}).get("channels")
        self.assertEqual(channels, {"stdout": 2, "stderr": 9})

    @regression("TM-01")
    def test_tm01_stderr_only_bash_is_recorded(self):
        ev = self._run("tm01-stderr", {"stdout": "", "stderr": "Traceback: boom",
                                       "interrupted": False, "isImage": False})
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].get("metadata") or {}).get("channels"),
                         {"stderr": 15})

    @regression("TM-01")
    def test_tm01_read_file_content_is_recorded(self):
        ev = self._run("tm01-read", {"type": "text", "file": {
            "filePath": "/p/a.py", "content": "x = 1\n" * 50, "numLines": 50}},
            tool="Read")
        self.assertEqual(len(ev), 1)
        self.assertGreater(ev[0]["kept"], 0)
        self.assertIsNone(ev[0]["raw"])

    @regression("TM-01")
    def test_tm01_raw_output_length_never_makes_a_measurement(self):
        payload = {"hook_event_name": "PostToolUse", "session_id": "tm01-raw",
                   "tool_name": "Bash", "tool_response": {"stdout": "short"},
                   "raw_output_length": 100000}
        proc = run_hook("hook_record.py", json.dumps(payload), self.base)
        self.assertEqual(proc.returncode, 0)
        ev = self._events("tm01-raw")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["measurement_status"], "unknown_raw")


if __name__ == "__main__":
    unittest.main()
