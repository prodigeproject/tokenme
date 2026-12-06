"""Everything experimental is off by default (P3-9).

Before the confirmatory run, the shipped defaults must be measurement only:
no policy injection (P1-7), no tool-output compression (P3-5), no compaction
continuity (P3-7) and no router v4 task modes (P1-6). Each feature is checked
at its switch, in the generated hook config and, as the hosts run it, in the
hook entry under a scrubbed sandbox env.

From P4-3 on, a feature may default on only through its confirmatory gate
(tokenme/defaults.py, tests/test_defaults_match_gates.py); a check here is
skipped for a feature whose gate passed.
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import _experimental, defaults, layer4, policy, router  # noqa: E402
from tokenme.compress import policy_state  # noqa: E402
from _support import ROOT, SCRUB, run_cli, sandbox_env  # noqa: E402

ENTRY = ROOT / "tokenme" / "hooks" / "entry.py"
OPT_IN_MODES = ("session-start", "subagent-start", "post-tool-use", "post-tool-batch",
                "pre-compact")
SWITCHES = (policy.ENV, policy_state.ENV_COMPRESS, layer4.CONTINUITY_ENV, _experimental.ENV)


def _gated(feature):
    """Skip when *feature*'s confirmatory gate passed (P4-3)."""
    return unittest.skipIf(defaults.enabled(feature),
                           "%s defaults on: its confirmatory gate passed" % feature)


class TestSwitches(unittest.TestCase):

    def test_switch_vars_are_scrubbed_by_the_sandbox(self):
        for var in SWITCHES[:3]:
            self.assertIn(var, SCRUB)

    @_gated("policy")
    def test_policy_off(self):
        self.assertIsNone(policy.selected({}))

    @_gated("compress")
    def test_compression_off(self):
        self.assertFalse(policy_state.hook_enabled({}))
        # the shipped build flag keeps the hook option refused (P3-4 not passed)
        self.assertFalse(policy_state.offline_gate_passed())

    @_gated("continuity")
    def test_continuity_off(self):
        self.assertFalse(layer4.continuity_enabled({}))

    def test_experimental_task_modes_off(self):
        env = {k: v for k, v in os.environ.items() if k != _experimental.ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(_experimental.enabled())
            self.assertFalse(router.experimental_task_modes())


class TestHookConfigs(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p39-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def commands(self, doc):
        return [h["command"] for entries in doc["hooks"].values()
                for e in entries for h in e["hooks"]]

    @unittest.skipIf(any(defaults.enabled(f) for f in defaults.FEATURES),
                     "a confirmatory gate passed")
    def test_print_hooks_default_has_no_opt_in_entries(self):
        for host in ("claude-code", "codex"):
            with self.subTest(host=host):
                proc = run_cli(["print-hooks", "--host", host], self.base)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                doc = json.loads(proc.stdout.decode("utf-8"))
                for cmd in self.commands(doc):
                    for mode in OPT_IN_MODES:
                        self.assertNotIn(" %s" % mode, cmd)
                for event in ("SessionStart", "SubagentStart", "PreCompact", "PostToolBatch"):
                    self.assertNotIn(event, doc["hooks"])

    @unittest.skipIf(defaults.policy_enabled or defaults.continuity_enabled,
                     "a confirmatory gate passed")
    def test_plugin_hooks_gate_policy_and_ship_no_compress_or_continuity(self):
        doc = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        for event in ("SessionStart", "SubagentStart"):
            for e in doc["hooks"].get(event, []):
                for h in e["hooks"]:
                    self.assertIn('[ -n "$TOKENME_POLICY" ]', h["command"])
        for cmd in self.commands(doc):
            for mode in ("post-tool-use", "post-tool-batch", "pre-compact"):
                self.assertNotIn(" %s" % mode, cmd)
        self.assertNotIn("PreCompact", doc["hooks"])


class TestHookEntryDefaults(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p39-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def run_entry(self, mode, payload):
        proc = subprocess.run([sys.executable, "-S", str(ENTRY), mode],
                              input=json.dumps(payload).encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=sandbox_env(self.base), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    @unittest.skipIf(any(defaults.enabled(f) for f in defaults.FEATURES),
                     "a confirmatory gate passed")
    def test_entry_prints_nothing_by_default(self):
        transcript = self.base / "t.jsonl"
        transcript.write_text("", encoding="utf-8")
        common = {"session_id": "d1", "transcript_path": str(transcript),
                  "cwd": str(self.base)}
        big = "\n".join("line %d: PASSED tests/test_x.py::test_%d" % (i, i)
                        for i in range(400))
        cases = {
            "session-start": dict(common, hook_event_name="SessionStart", source="startup"),
            "subagent-start": dict(common, hook_event_name="SubagentStart"),
            "post-tool-use": dict(common, hook_event_name="PostToolUse", tool_name="Bash",
                                  tool_input={"command": "pytest -q"},
                                  tool_response={"stdout": big, "stderr": "",
                                                 "interrupted": False}),
            "pre-compact": dict(common, hook_event_name="PreCompact", trigger="auto"),
        }
        for mode, payload in cases.items():
            with self.subTest(mode=mode):
                self.assertEqual(self.run_entry(mode, payload), b"")
        state = self.base / "tokenme-home" / "state"
        self.assertEqual(list(state.glob("*.ckpt")) if state.exists() else [], [])
        self.assertFalse((self.base / "tokenme-home" / "recall").exists())


if __name__ == "__main__":
    unittest.main()
