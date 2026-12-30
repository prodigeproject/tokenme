"""Coexistence with shipped competitors (P2-4), black-box through the hook.

tokenme/hooks/entry.py runs as the hosts run it, in a sandboxed TOKENME_HOME.
No competitor is installed: the payloads stand in for what the host passes
to TokenMe's PostToolUse hook *after* another product acted (rtk's PreToolUse
rewrite `git log` -> `rtk git log`, a squeez-style output header), and the
transcripts are synthetic Claude Code shapes with a second product's
SessionStart context next to TokenMe's. The live check is the P2-4 wiring
run in the container (deferred).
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

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _support import sandbox_env  # noqa: E402
from tokenme import coexist, policy  # noqa: E402

ENTRY = ROOT / "tokenme" / "hooks" / "entry.py"
PID = "C2"


class _Case(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-coexist-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def run_entry(self, mode, payload, **env):
        proc = subprocess.run([sys.executable, "-S", str(ENTRY), mode],
                              input=json.dumps(payload).encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=sandbox_env(self.base, env), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def events(self, sid):
        p = self.base / "tokenme-home" / "sessions" / (sid + ".jsonl")
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x]


def bash_payload(sid, command, stdout):
    return {"hook_event_name": "PostToolUse", "session_id": sid, "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False,
                              "isImage": False}}


GIT_LOG = "".join("commit %040x\nAuthor: a <a@example.invalid>\n\n    change %d\n\n" % (i, i)
                  for i in range(1, 30))


class ForeignTransformTest(_Case):

    def test_coexistence_rtk_single_transform(self):
        """With rtk's PreToolUse rewrite, each `git log` gets exactly one
        transform (rtk's): TokenMe prints nothing and records
        'skipped_foreign_transform'."""
        for i, cmd in enumerate(("rtk git log -n 30", "cd repo && rtk git log --stat")):
            sid = "rtk%d" % i
            out = self.run_entry("record", bash_payload(sid, cmd, GIT_LOG))
            self.assertEqual(out, b"")            # no updatedToolOutput from TokenMe
            ev = self.events(sid)
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0]["metadata"]["skipped_foreign_transform"], "command:rtk")

    def test_own_command_is_not_skipped(self):
        out = self.run_entry("record", bash_payload("own", "git log -n 30", GIT_LOG))
        self.assertEqual(out, b"")
        ev = self.events("own")
        self.assertEqual(len(ev), 1)
        self.assertNotIn("skipped_foreign_transform", ev[0]["metadata"])

    def test_foreign_output_marker(self):
        text = "# squeez [git log] 900->300 tokens\n" + GIT_LOG[:400]
        self.run_entry("record", bash_payload("sq", "git log -n 30", text))
        self.assertEqual(self.events("sq")[0]["metadata"]["skipped_foreign_transform"],
                         "output:squeez")

    def test_unit_rules(self):
        self.assertEqual(coexist.foreign_command("rtk gain"), "command:rtk")
        self.assertEqual(coexist.foreign_command("FOO=1 squeez wrap git status"),
                         "command:squeez")
        self.assertIsNone(coexist.foreign_command("git log | grep rtk"))
        self.assertIsNone(coexist.foreign_command("echo rtk"))
        self.assertIsNone(coexist.foreign_command(None))
        self.assertIsNone(coexist.foreign_output("# squeezed nothing"))
        self.assertIsNone(coexist.foreign_transform({"tool_name": "Read"}, "# squeez x"))


def _ctx_line(text, uid):
    return json.dumps({"type": "attachment", "sessionId": "co", "uuid": uid,
                       "attachment": {"type": "hook_additional_context",
                                      "hookEvent": "SessionStart", "content": [text]}})


class PolicyMarkerOnceTest(_Case):
    """With another SessionStart product active (a ponytail stand-in), the
    TokenMe marker appears exactly once per (re)start."""

    OTHER = "OTHER PRODUCT RULESET (synthetic stand-in for a second SessionStart plugin)"

    def session_start(self, source, transcript):
        payload = {"hook_event_name": "SessionStart", "session_id": "co", "source": source,
                   "transcript_path": str(transcript), "cwd": str(self.base)}
        return self.run_entry("session-start", payload, TOKENME_POLICY=PID)

    def test_coexistence_policy_marker_once(self):
        mark = policy.marker(PID)
        transcript = self.base / "co.jsonl"
        lines = []
        # startup: both products inject; TokenMe's output is one context object
        out = self.session_start("startup", transcript)
        ctx = json.loads(out.decode("ascii"))["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(ctx.count(mark), 1)
        lines += [_ctx_line(self.OTHER, "p1"), _ctx_line(ctx, "t1")]
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # resume: the marker is still in context, so TokenMe adds nothing
        self.assertEqual(self.session_start("resume", transcript), b"")
        lines.append(_ctx_line(self.OTHER, "p2"))
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        live = "\n".join(lines)
        self.assertEqual(live.count(mark), 1)
        # compaction drops it: compact re-injects exactly once after the boundary
        lines.append(json.dumps({"type": "system", "subtype": "compact_boundary",
                                 "sessionId": "co", "uuid": "b1"}))
        out = self.session_start("compact", transcript)
        ctx2 = json.loads(out.decode("ascii"))["hookSpecificOutput"]["additionalContext"]
        lines += [_ctx_line(self.OTHER, "p3"), _ctx_line(ctx2, "t2")]
        after = "\n".join(lines).split("compact_boundary", 1)[1]
        self.assertEqual(after.count(mark), 1)
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(self.session_start("resume", transcript), b"")


if __name__ == "__main__":
    unittest.main()
