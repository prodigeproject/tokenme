"""SessionStart / SubagentStart policy injection (P1-7).

Black-box: tokenme/hooks/entry.py runs as the hosts run it
(<python> -S <root>/tokenme/hooks/entry.py session-start|subagent-start) in a
sandboxed TOKENME_HOME. tests/fixtures/transcripts/resume_with_marker.jsonl
is a synthetic transcript in the Claude Code shape (not a captured session)
whose SessionStart context holds the C2 marker.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import policy  # noqa: E402
from tokenme.hooks import entry  # noqa: E402
from _support import ROOT, run_cli, sandbox_env  # noqa: E402
from test_invariants import hook_output_violations  # noqa: E402

ENTRY = ROOT / "tokenme" / "hooks" / "entry.py"
RESUME_FIXTURE = ROOT / "tests" / "fixtures" / "transcripts" / "resume_with_marker.jsonl"
SOURCES = ("startup", "resume", "clear", "compact")


class _Case(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p17-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def run_entry(self, mode, payload, **env):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        proc = subprocess.run([sys.executable, "-S", str(ENTRY), mode], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=sandbox_env(self.base, env), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        return proc.stdout

    def events(self, sid):
        p = self.base / "tokenme-home" / "sessions" / (sid + ".jsonl")
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x]

    def payload(self, source, sid="s1", **extra):
        d = {"hook_event_name": "SessionStart", "session_id": sid, "source": source,
             "transcript_path": str(self.base / "missing.jsonl"), "cwd": str(self.base)}
        d.update(extra)
        return d


class TestDefaultOff(_Case):

    def test_default_off(self):
        for mode in entry.INJECT_MODES:
            for source in SOURCES:
                with self.subTest(mode=mode, source=source):
                    self.assertEqual(self.run_entry(mode, self.payload(source)), b"")
        self.assertEqual(self.events("s1"), [])

    def test_unknown_value_and_kill_switch(self):
        self.assertEqual(self.run_entry("session-start", self.payload("startup"),
                                        TOKENME_POLICY="C7"), b"")
        self.assertEqual(self.run_entry("session-start", self.payload("startup"),
                                        TOKENME_POLICY="C2", TOKENME_DISABLE="1"), b"")


class TestInjection(_Case):

    def test_byte_stable(self):
        outs = set()
        for i, source in enumerate(SOURCES):
            for sid, ts in (("alpha-1", "2026-11-06T10:00:00Z"), ("beta-2", "2027-01-01T00:00:00Z")):
                p = self.payload(source, sid=sid, timestamp=ts,
                                 transcript_path=str(self.base / ("t%d.jsonl" % i)))
                out = self.run_entry("session-start", p, TOKENME_POLICY="C2")
                outs.add(hashlib.sha256(out).hexdigest())
        self.assertEqual(len(outs), 1)
        doc = json.loads(out.decode("ascii"))
        self.assertEqual(hook_output_violations(out), [])
        self.assertEqual(doc, {"hookSpecificOutput": {
            "hookEventName": "SessionStart", "additionalContext": policy.text("C2")}})
        self.assertLessEqual(len(doc["hookSpecificOutput"]["additionalContext"]),
                             policy.MAX_CHARS)

    def test_subagent_start(self):
        # the subagent payload carries the parent's transcript, which holds the
        # marker: a subagent still gets its own injection
        p = {"hook_event_name": "SubagentStart", "session_id": "s1", "agent_id": "a1",
             "agent_type": "general-purpose", "transcript_path": str(RESUME_FIXTURE)}
        out = self.run_entry("subagent-start", p, TOKENME_POLICY="C2")
        doc = json.loads(out.decode("ascii"))
        self.assertEqual(doc["hookSpecificOutput"]["hookEventName"], "SubagentStart")
        self.assertEqual(doc["hookSpecificOutput"]["additionalContext"], policy.text("C2"))

    def test_resume_idempotent(self):
        p = self.payload("resume", transcript_path=str(RESUME_FIXTURE))
        self.assertEqual(self.run_entry("session-start", p, TOKENME_POLICY="C2"), b"")
        self.assertEqual(self.events("s1"), [])
        # compact always re-injects, even with the marker in the transcript
        p = self.payload("compact", transcript_path=str(RESUME_FIXTURE))
        self.assertNotEqual(self.run_entry("session-start", p, TOKENME_POLICY="C2"), b"")
        # another policy's marker is not the same marker
        p = self.payload("resume", transcript_path=str(RESUME_FIXTURE))
        self.assertNotEqual(self.run_entry("session-start", p, TOKENME_POLICY="C1"), b"")

    def test_resume_after_compaction_boundary_reinjects(self):
        t = self.base / "compacted.jsonl"
        boundary = {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}
        t.write_bytes(RESUME_FIXTURE.read_bytes() + (json.dumps(boundary) + "\n").encode("utf-8"))
        p = self.payload("resume", transcript_path=str(t))
        self.assertNotEqual(self.run_entry("session-start", p, TOKENME_POLICY="C2"), b"")

    def test_quoted_marker_does_not_suppress_injection(self):
        # tool output or user text that quotes the policy is not an injection
        for name, entry_doc in (
                ("tool_result", {"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "content": policy.text("C2")}]}}),
                ("user_text", {"type": "user", "message": {"role": "user",
                                                           "content": policy.text("C2")}}),
                ("other_attachment", {"type": "attachment", "attachment": {
                    "type": "file", "content": [policy.text("C2")]}})):
            with self.subTest(shape=name):
                t = self.base / (name + ".jsonl")
                t.write_text(json.dumps(entry_doc) + "\n", encoding="utf-8")
                self.assertNotEqual(entry.inject("session-start", "C2", {
                    "source": "resume", "transcript_path": str(t)}), b"")

    def test_compact_boundary_word_in_text_is_not_a_boundary(self):
        t = self.base / "word.jsonl"
        t.write_bytes(RESUME_FIXTURE.read_bytes() + (json.dumps(
            {"type": "user", "message": {"role": "user",
                                         "content": "what is a compact_boundary?"}})
            + "\n").encode("utf-8"))
        self.assertEqual(entry.inject("session-start", "C2", {
            "source": "resume", "transcript_path": str(t)}), b"")

    def test_bad_payload_still_injects_and_exits_0(self):
        for raw in (b"", b"not json", b"[1,2]"):
            out = self.run_entry("session-start", raw, TOKENME_POLICY="C1")
            self.assertEqual(json.loads(out.decode("ascii"))["hookSpecificOutput"]
                             ["additionalContext"], policy.text("C1"))

    def test_overhead_event(self):
        for pid in ("C3", "N3"):
            sid = "ov-" + pid
            self.run_entry("session-start", self.payload("startup", sid=sid), TOKENME_POLICY=pid)
            self.run_entry("session-start", self.payload("compact", sid=sid), TOKENME_POLICY=pid)
            self.run_entry("session-start", self.payload(
                "resume", sid=sid, transcript_path=str(RESUME_FIXTURE)), TOKENME_POLICY=pid)
            evs = [e for e in self.events(sid) if e["kind"] == "policy_injection"]
            # startup + compact inject; this resume transcript holds C2's marker,
            # not this policy's, so it injects too
            self.assertEqual(len(evs), 3)
            n = policy.O200K[pid][1]
            for e in evs:
                self.assertEqual((e["raw"], e["kept"], e["saved"]), (0, n, -n))
                self.assertEqual(e["method"], "tiktoken:o200k_base")
                self.assertEqual(e["layer"], 4)
                self.assertEqual(e["metadata"]["marker"], policy.marker(pid))
            self.assertEqual([e["metadata"]["source"] for e in evs],
                             ["startup", "compact", "resume"])
        proc = run_cli(["report", "--session", "ov-C3", "--json"], self.base)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_no_event_when_nothing_injected(self):
        self.run_entry("session-start", self.payload(
            "resume", transcript_path=str(RESUME_FIXTURE)), TOKENME_POLICY="C2")
        self.assertEqual(self.events("s1"), [])


class TestActivationDryRun(unittest.TestCase):
    """Offline stand-in for the P1-7 activation gate: 10 tasks x k=3 x 2 hosts.

    NOT the gate. It replays the hook calls a host would make (startup, a
    resume of the same transcript, a forced compaction) through entry.inject()
    and counts the marker in the context the mock keeps. The real gate needs
    60 live sessions (deferred; not executed).
    """

    def test_marker_once_at_start_and_once_after_compact(self):
        pid = "C2"
        mark = policy.marker(pid)
        ok = 0
        with tempfile.TemporaryDirectory() as d:
            for host in ("claude-code", "codex"):
                for task in range(10):
                    for k in range(3):
                        t = pathlib.Path(d) / ("%s-%d-%d.jsonl" % (host, task, k))
                        t.write_text("", encoding="utf-8")
                        context = []

                        def fire(source):
                            out = entry.inject("session-start", pid, {
                                "source": source, "transcript_path": str(t)})
                            if out:
                                ctx = json.loads(out.decode("ascii"))[
                                    "hookSpecificOutput"]["additionalContext"]
                                context.append(ctx)
                                with open(str(t), "a", encoding="utf-8") as f:
                                    f.write(json.dumps({"type": "attachment",
                                                        "content": [ctx]}) + "\n")
                        fire("startup")
                        fire("resume")
                        start = sum(c.count(mark) for c in context)
                        with open(str(t), "a", encoding="utf-8") as f:
                            f.write('{"type":"system","subtype":"compact_boundary"}\n')
                        context = []
                        fire("compact")
                        after = sum(c.count(mark) for c in context)
                        ok += start == 1 and after == 1
        self.assertEqual(ok, 60)


class TestDefaultEnvInProcess(unittest.TestCase):

    def test_selected_is_none_without_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TOKENME_POLICY", None)
            self.assertIsNone(policy.selected())


if __name__ == "__main__":
    unittest.main()
