"""P3-5 harm proxy: recalls and quick re-runs after a compressed Bash result,
per-kind harm rates, auto-demotion in $TOKENME_HOME/config.json, restore."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests"), str(ROOT / "tests" / "compress")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _support import sandbox_env  # noqa: E402
from tokenme import hostcaps, tracker  # noqa: E402
from tokenme.compress import policy_state as ps  # noqa: E402
from tokenme.compress.recall import recall_id_in_command  # noqa: E402

RID = "0123456789abcdef"


class _Base(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-harm-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        p = mock.patch.dict(os.environ, sandbox_env(self.base), clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.n = 0

    def transform(self, kind="pytest", sid="s", command=None, rid=None):
        self.n += 1
        tid = "t%04d" % self.n
        ps.observe_bash(sid, command or "pytest -q tests/m%d" % self.n,
                        {"id": tid, "kind": kind, "recall_id": rid or "%016x" % self.n})
        return tid, rid or "%016x" % self.n

    def other(self, sid="s"):
        self.n += 1
        return ps.observe_bash(sid, "echo %d" % self.n)


class TestHarmProxy(_Base):

    def test_harm_rate_from_recalls(self):
        rids = [self.transform()[1] for _ in range(10)]
        for rid in rids[:3]:
            harms = ps.observe_bash("s", "tokenme recall %s --lines 1:40" % rid)
            self.assertEqual([h["how"] for h in harms], ["recall"])
        ps.observe_bash("s", "tokenme recall %s" % rids[0])        # counted once
        self.assertAlmostEqual(ps.harm_rate("pytest"), 0.3)

    def test_demoted_at_20_events_not_19_and_restored_by_config(self):
        rids = [self.transform()[1] for _ in range(19)]
        for rid in rids[:5]:                                       # 5/19 = 26%
            ps.observe_bash("s", "python -m tokenme recall " + rid)
        self.assertTrue(ps.kind_enabled("pytest"))
        self.assertEqual(ps.pop_notices(), [])
        self.transform()                                           # 5/20 = 25% > 20%
        self.assertFalse(ps.kind_enabled("pytest"))
        cfg = json.loads((self.base / "tokenme-home" / "config.json").read_text())
        self.assertEqual(cfg[ps.CONFIG_KEY]["pytest"], "demoted")
        notes = ps.pop_notices()
        self.assertEqual(len(notes), 1)
        self.assertIn("auto-demoted", notes[0])
        self.assertEqual(ps.pop_notices(), [])                     # reported once
        self.assertTrue(ps.kind_enabled("cargo_test"))             # other kinds untouched
        # the user restores it: the toggle wins and the counts restart
        cfg[ps.CONFIG_KEY]["pytest"] = "enabled"
        (self.base / "tokenme-home" / "config.json").write_text(json.dumps(cfg))
        self.assertTrue(ps.kind_enabled("pytest"))
        self.other()
        st = ps.load_state()["kinds"]["pytest"]
        self.assertEqual((st["events"], st["harms"], st["demoted"]), (0, 0, False))

    def test_demotion_never_rewrites_an_unparseable_config(self):
        # review: a typo in config.json used to be replaced by {compress_kinds}
        cfg_path = self.base / "tokenme-home" / "config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        typo = '{"retention_days": 30, "other": "x",}'
        cfg_path.write_text(typo, encoding="utf-8")
        rids = [self.transform()[1] for _ in range(ps.DEMOTE_MIN_EVENTS)]
        for rid in rids:
            ps.observe_bash("s", "tokenme recall " + rid)
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), typo)
        self.assertTrue(ps.load_state()["kinds"]["pytest"]["demoted"])
        self.assertFalse(ps.kind_enabled("pytest"))         # honoured from the state file
        notes = ps.pop_notices()
        self.assertEqual(len(notes), 1)
        self.assertIn("does not parse", notes[0])

    def test_no_demotion_at_or_below_20pct(self):
        rids = [self.transform()[1] for _ in range(20)]
        for rid in rids[:4]:                                       # exactly 20%
            ps.observe_bash("s", "tokenme recall " + rid)
        self.assertTrue(ps.kind_enabled("pytest"))

    def test_rerun_detection(self):
        self.transform(command="pytest  -q")
        harms = ps.observe_bash("s", "pytest -q")
        self.assertEqual([h["how"] for h in harms], ["rerun"])
        self.transform(command="pytest -q tests/a")
        self.assertEqual(ps.observe_bash("s", "pytest -q tests/b"), [])

    def test_rerun_window_is_the_next_3_bash_calls(self):
        self.transform(command="cargo test", kind="cargo_test")
        self.other()
        self.other()
        self.assertEqual(len(ps.observe_bash("s", "cargo test")), 1)       # 3rd call
        self.transform(command="make check", kind="test_generic")
        for _ in range(3):
            self.other()
        self.assertEqual(ps.observe_bash("s", "make check"), [])           # 4th call

    def test_sessions_are_separate(self):
        self.transform(command="pytest -q", sid="a")
        self.assertEqual(ps.observe_bash("b", "pytest -q"), [])

    def test_state_stores_no_command_text(self):
        self.transform(command="pytest -q --secret-flag-xyz")
        blob = (self.base / "tokenme-home" / "compress_state.json").read_text()
        self.assertNotIn("secret-flag-xyz", blob)

    def test_recall_id_in_command(self):
        for cmd in ("tokenme recall %s" % RID, "python -m tokenme recall %s --lines 3:9" % RID,
                    "C:\\venv\\Scripts\\tokenme.exe recall %s" % RID,
                    "cd x && tokenme recall '%s'" % RID, "/usr/bin/tokenme recall %s | head" % RID):
            self.assertEqual(recall_id_in_command(cmd), RID, cmd)
        for cmd in ("tokenme recall", "tokenme recall XYZ", "echo tokenme", "tokenme recall --gc",
                    "notokenme recall %s" % RID, None, "tokenme recall %sZZ" % RID):
            self.assertIsNone(recall_id_in_command(cmd), cmd)

    def test_accept_margin(self):
        self.assertFalse(ps.accept(100, 70, 1000, 700))      # 30 < 1.3 x 24
        self.assertTrue(ps.accept(100, 60, 1000, 600))
        self.assertFalse(ps.accept(1000, 860, 1000, 860))    # 140 < 1.3 x 100
        self.assertFalse(ps.accept(1000, 500, 1000, 900))    # bytes saved < 15%
        self.assertFalse(ps.accept(0, 0, 0, 0))


class TestHarmThroughTheHook(_Base):

    def test_recall_after_a_rewrite_is_a_harm_and_a_recall_cost(self):
        from _compsupport import pytest_v_output
        from tokenme.hooks import entry
        with mock.patch.dict(os.environ, {"TOKENME_COMPRESS": "bash"}), \
                mock.patch.object(ps, "offline_gate_passed", return_value=True):
            p = {"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                 "tool_input": {"command": "pytest -v"}, "tool_use_id": "a",
                 "tool_response": {"stdout": pytest_v_output(80, ()), "stderr": "",
                                   "interrupted": False, "isImage": False}}
            out = entry.post_tool_use(p, hostcaps.MIN_HOST_VERSION)
            self.assertTrue(out)
            rid = tracker.load_session("s1")[0]["metadata"]["recall_id"]
            r = dict(p, tool_input={"command": "tokenme recall %s" % rid}, tool_use_id="b",
                     tool_response={"stdout": "x\n" * 200, "stderr": "", "interrupted": False,
                                    "isImage": False})
            self.assertEqual(entry.post_tool_use(r, hostcaps.MIN_HOST_VERSION), b"")
        self.assertEqual(ps.harm_rate("pytest"), 1.0)
        net = tracker.net_session(tracker.load_session("s1"))
        self.assertEqual(net["recall_events"], 1)
        self.assertGreater(net["recall_cost"], 0)


if __name__ == "__main__":
    unittest.main()
