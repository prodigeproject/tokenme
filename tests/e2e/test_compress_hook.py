"""P3-5: opt-in PostToolUse(Bash) compression through tokenme/hooks/entry.py.

The P3-4 build flag says passed=false, so the shipped hook never rewrites
anything. These tests patch that flag (in-process) to exercise the rewrite
path; every other condition is real. TM-01: the hooks never emitted
updatedToolOutput; now they do, only on this opt-in path, with the exact
Bash shape. Payloads are synthetic (docs-derived shapes, tests/fixtures/host).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
for _p in (str(ROOT), str(ROOT / "tests"), str(ROOT / "tests" / "compress")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _support import sandbox_env  # noqa: E402
from _compsupport import cargo_output, git_log_output, pytest_v_output  # noqa: E402
from tokenme import cli, hostcaps, tracker  # noqa: E402
from tokenme.compress import policy_state  # noqa: E402
from tokenme.hooks import entry  # noqa: E402

ENTRY = ROOT / "tokenme" / "hooks" / "entry.py"
VERSION = hostcaps.MIN_HOST_VERSION


def bash(stdout, command="pytest -v", tuid="tu1", sid="s1", **resp):
    r = {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False}
    r.update(resp)
    return {"session_id": sid, "transcript_path": "x.jsonl", "cwd": "/w",
            "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_response": r, "tool_use_id": tuid}


def batch(visible, tuid="tu1", sid="s1"):
    return {"session_id": sid, "hook_event_name": "PostToolBatch",
            "tool_calls": [{"tool_name": "Bash", "tool_use_id": tuid,
                            "tool_input": {"command": "x"}, "tool_response": visible}]}


def _large_diff(files=40, lines=60):
    """A git diff over the host's inline cap: *files* new files."""
    out = []
    for i in range(files):
        p = "src/mod_%02d.py" % i
        out += ["diff --git a/%s b/%s" % (p, p), "new file mode 100644",
                "index 0000000..%07x" % (i + 1), "--- /dev/null", "+++ b/%s" % p,
                "@@ -0,0 +1,%d @@" % lines]
        out += ["+def handler_%02d_%03d(request, response): return compute(request, %d)" % (i, k, k)
                for k in range(lines)]
    return "\n".join(out) + "\n"


def fixtures():
    """20 compressible Bash results (passing and masked test runs, git log)."""
    out = []
    for n in (40, 60, 80, 120, 200):
        out.append((pytest_v_output(n, ()), "pytest -v"))
    for n in (60, 90, 150):
        out.append((pytest_v_output(n, (3, n - 5)), "pytest -v || true"))
    for n in (40, 80, 120, 160):
        out.append((cargo_output(n, ()), "cargo test"))
    for n in (60, 100):
        out.append((cargo_output(n, (7,)), "cargo test 2>&1 | tail -n 400"))
    for n in (12, 20, 30, 40, 50, 60):
        out.append((git_log_output(n), "git log -n %d" % n))
    return out


class _Hook(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p35-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        env = sandbox_env(self.base, {"TOKENME_COMPRESS": "bash"})
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        g = mock.patch.object(policy_state, "offline_gate_passed", return_value=True)
        g.start()
        self.addCleanup(g.stop)

    def run_hook(self, payload, version=VERSION):
        return entry.post_tool_use(payload, version)

    def events(self, sid="s1"):
        return tracker.load_session(sid)

    def skip_reason(self, sid="s1"):
        return [(e.get("metadata") or {}).get("compress_skip") for e in self.events(sid)]


class TestShape(_Hook):

    def test_tm01_shape_matches_the_bash_tool_response(self):
        fx = fixtures()
        self.assertEqual(len(fx), 20)
        for i, (stdout, cmd) in enumerate(fx):
            extra = {"stderr": "warning: x\n"} if i % 4 == 0 else {}
            if i == 7:
                extra["returnCodeInterpretation"] = "ok"     # an extra key is kept
            p = bash(stdout, cmd, tuid="t%d" % i, **extra)
            out = self.run_hook(p)
            self.assertTrue(out, (i, cmd, self.skip_reason()[-1:]))
            doc = json.loads(out)
            self.assertEqual(set(doc), {"hookSpecificOutput"})
            hso = doc["hookSpecificOutput"]
            self.assertEqual(set(hso), {"hookEventName", "updatedToolOutput"})
            self.assertEqual(hso["hookEventName"], "PostToolUse")
            new = hso["updatedToolOutput"]
            self.assertEqual(set(new), set(p["tool_response"]), i)
            for key in ("stderr", "interrupted", "isImage"):
                self.assertEqual(json.dumps(new[key]), json.dumps(p["tool_response"][key]))
            self.assertIn("[tokenme:", new["stdout"])
            self.assertLess(len(new["stdout"]), len(stdout))

    def test_pending_event_stores_counts_and_hashes_only(self):
        stdout = pytest_v_output(80, ())
        self.assertTrue(self.run_hook(bash(stdout)))
        (ev,) = self.events()
        self.assertEqual(ev["measurement_status"], tracker.TRANSFORM_PENDING)
        self.assertIsNone(ev["raw"])
        self.assertIsNone(ev["kept"])
        blob = json.dumps(ev)
        self.assertNotIn("test_case_001", blob)
        self.assertTrue(ev["metadata"]["line_hashes"])


class TestSkip(_Hook):

    def test_other_tools_never_rewrite(self):
        big = pytest_v_output(120, ())
        payloads = [
            {"tool_name": "Read", "tool_response": {"type": "text", "file": {"content": big}}},
            {"tool_name": "Grep", "tool_response": {"mode": "content", "content": big}},
            {"tool_name": "Glob", "tool_response": {"filenames": ["a"] * 300}},
            {"tool_name": "mcp__srv__tool", "tool_response": [{"type": "text", "text": big}]},
            {"tool_name": "WebFetch", "tool_response": {"result": big, "code": 200}},
            {"tool_name": "Edit", "tool_input": {"new_string": big}, "tool_response": {}},
        ]
        for p in payloads:
            p = dict(p, session_id="s1", hook_event_name="PostToolUse", tool_use_id="x")
            self.assertEqual(self.run_hook(p), b"", p["tool_name"])
        for flag in ("interrupted", "isImage"):
            self.assertEqual(self.run_hook(bash(big, **{flag: True})), b"", flag)

    def test_spill_opt_in_replaces_a_large_diff_with_its_overview(self):
        big = _large_diff()
        self.assertGreater(len(big), hostcaps.INLINE_CAP_CHARS)
        self.assertEqual(self.run_hook(bash(big, command="git diff")), b"")
        self.assertEqual(self.skip_reason()[-1], "skipped_host_spill")
        with mock.patch.dict(os.environ, {entry.ENV_SPILL: "1"}):
            out = self.run_hook(bash(big, command="git diff"))
        hso = json.loads(out)["hookSpecificOutput"]
        text = hso["updatedToolOutput"]["stdout"]
        self.assertLessEqual(len(text), hostcaps.INLINE_CAP_CHARS)
        self.assertIn("git diff overview", text)
        for i in range(40):
            self.assertIn("src/mod_%02d.py (+" % i, text)
        self.assertNotIn("permissionDecision", hso)

    def test_host_spill_and_failure_event(self):
        self.assertEqual(self.run_hook(bash("x" * 40000 + "\n")), b"")
        self.assertEqual(self.skip_reason()[-1], "skipped_host_spill")
        fail = {"session_id": "s1", "hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                "tool_input": {"command": "pytest -v"}, "tool_use_id": "f",
                "error": "Exit code 1\n" + pytest_v_output(80, (3,)), "is_interrupt": False}
        self.assertEqual(self.run_hook(fail), b"")
        self.assertEqual(self.skip_reason()[-1], entry.SKIP_FAILURE)

    def test_off_by_default_and_gated(self):
        stdout = pytest_v_output(80, ())
        with mock.patch.dict(os.environ, {"TOKENME_COMPRESS": ""}):
            self.assertEqual(self.run_hook(bash(stdout)), b"")
        self.assertEqual(self.events()[-1]["measurement_status"], "unknown_raw")
        with mock.patch.object(policy_state, "offline_gate_passed", return_value=False):
            self.assertEqual(self.run_hook(bash(stdout)), b"")
        self.assertEqual(self.skip_reason()[-1], "skipped_gate_not_passed")
        for v in (None, "2.0.1", "garbage"):
            self.assertEqual(self.run_hook(bash(stdout), version=v), b"", v)
            self.assertEqual(self.skip_reason()[-1], "skipped_host_version")

    def test_shipped_build_flag_keeps_it_off(self):
        stdout = pytest_v_output(80, ())
        with mock.patch.object(policy_state, "offline_gate_passed",
                               side_effect=lambda path=None: policy_state.offline_gate(
                                   path)["passed"]):
            self.assertEqual(self.run_hook(bash(stdout)), b"")


class TestFailOpen(_Hook):

    def test_deadline_and_exceptions(self):
        stdout = pytest_v_output(80, ())

        def slow(*a, **k):
            time.sleep(1.0)
            raise AssertionError("never reached in time")

        with mock.patch("tokenme.compress.compress", side_effect=slow):
            t0 = time.perf_counter()
            out = self.run_hook(bash(stdout))
            wall = time.perf_counter() - t0
        self.assertEqual(out, b"")
        self.assertLess(wall, 0.4)
        self.assertEqual(self.skip_reason()[-1], "skipped_deadline")
        with mock.patch("tokenme.compress.compress", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_hook(bash(stdout)), b"")
        with mock.patch.object(entry, "post_tool_use", side_effect=RuntimeError("boom")), \
                mock.patch.object(entry, "_write_stdout") as w, \
                mock.patch("tokenme._hook.read_payload", return_value=bash(stdout)):
            entry.run("post-tool-use", None, VERSION)      # must not raise
            w.assert_not_called()

    def test_subprocess_exit_0_and_no_stdout(self):
        env = sandbox_env(self.base / "sp", {"TOKENME_COMPRESS": "bash"})
        for data in (b"{not json", b"", json.dumps(bash(pytest_v_output(80, ()))).encode()):
            proc = subprocess.run([sys.executable, "-S", str(ENTRY), "post-tool-use", VERSION],
                                  input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")        # the shipped flag is passed=false


class TestConfirmation(_Hook):

    def _rewrite(self, tuid="tu1"):
        out = self.run_hook(bash(pytest_v_output(80, (3, 9)), "pytest -v || true", tuid=tuid))
        return json.loads(out)["hookSpecificOutput"]["updatedToolOutput"]["stdout"]

    def test_exact_and_reformatted_visible_text_is_measured(self):
        a = self._rewrite("a")
        b = self._rewrite("b")
        entry.post_tool_batch(batch(a, "a"))
        reflowed = "\r\n".join("  " + l.replace(" ", "\t") + "  " for l in b.split("\n"))
        entry.post_tool_batch(batch([{"type": "text", "text": reflowed}], "b"))
        agg = tracker.aggregate(self.events())
        self.assertEqual(agg["transform_confirmed_events"], 2)
        self.assertEqual(agg["transform_pending_events"], 0)
        self.assertGreater(agg["saved_tokens"], 0)
        measured = [e for e in self.events() if e["measurement_status"] == "measured"]
        self.assertEqual({e["metadata"]["confirmed_by"] for e in measured}, {"containment"})
        # a second batch for the same call does not count it twice
        entry.post_tool_batch(batch(a, "a"))
        self.assertEqual(tracker.aggregate(self.events())["transform_confirmed_events"], 2)

    def test_visible_text_without_marker_is_unconfirmed(self):
        a = self._rewrite("a")
        no_marker = "\n".join(l for l in a.split("\n") if "[tokenme:" not in l)
        entry.post_tool_batch(batch(no_marker, "a"))
        agg = tracker.aggregate(self.events())
        self.assertEqual(agg["transform_unconfirmed_events"], 1)
        self.assertEqual(agg["measured_events"], 0)
        self.assertIsNone(agg["saved_tokens"])
        self.assertEqual(tracker.net_session(self.events())["confirmed_savings"], 0)

    def test_raw_output_visible_is_unconfirmed(self):
        stdout = pytest_v_output(80, (3, 9))
        self.run_hook(bash(stdout, "pytest -v || true", tuid="a"))
        entry.post_tool_batch(batch(stdout, "a"))       # host ignored the rewrite
        self.assertEqual(tracker.aggregate(self.events())["transform_unconfirmed_events"], 1)


class TestNoTiktoken(unittest.TestCase):

    def test_tiktoken_never_imported_in_200_invocations(self):
        base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p35-tt-"))
        self.addCleanup(shutil.rmtree, str(base), True)
        code = (
            "import sys\n"
            "sys.path[:0] = [%r, %r]\n"
            "from unittest import mock\n"
            "from _compsupport import pytest_v_output\n"
            "from tokenme.compress import policy_state\n"
            "from tokenme.hooks import entry\n"
            "outs = 0\n"
            "with mock.patch.object(policy_state, 'offline_gate_passed', return_value=True):\n"
            "    for i in range(200):\n"
            "        p = {'session_id': 's', 'hook_event_name': 'PostToolUse', 'tool_name': 'Bash',\n"
            "             'tool_input': {'command': 'pytest -v t%%d' %% i}, 'tool_use_id': 't%%d' %% i,\n"
            "             'tool_response': {'stdout': pytest_v_output(40 + i %% 50, ()),\n"
            "                               'stderr': '', 'interrupted': False, 'isImage': False}}\n"
            "        outs += bool(entry.post_tool_use(p, %r))\n"
            "print(outs, 'tiktoken' in sys.modules)\n"
        ) % (str(ROOT), str(ROOT / "tests" / "compress"), VERSION)
        proc = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=300,
                              env=sandbox_env(base, {"TOKENME_COMPRESS": "bash"}))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs, loaded = proc.stdout.decode().split()
        self.assertEqual(int(outs), 200)
        self.assertEqual(loaded, "False")


class TestPrintHooks(unittest.TestCase):

    def cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_codex_compress_exits_2_with_explanation(self):
        rc, out, err = self.cli(["print-hooks", "--host", "codex", "--compress",
                                 "--python", sys.executable])
        self.assertEqual(rc, 2)
        self.assertIn("cannot replace tool output", err)
        self.assertEqual(out, "")

    def test_not_exposed_until_the_gate_passed(self):
        rc, out, err = self.cli(["print-hooks", "--compress", "--python", sys.executable])
        self.assertEqual(rc, 2)
        self.assertIn("offline held-out gate has not passed", err)

    def test_config_when_the_gate_passed(self):
        with mock.patch.object(policy_state, "offline_gate",
                               return_value={"passed": True}):
            rc, _, err = self.cli(["print-hooks", "--compress", "--python", sys.executable,
                                   "--shell", "bash"])
            self.assertEqual(rc, 2)                     # no --host-version
            rc, out, _ = self.cli(["print-hooks", "--compress", "--python", sys.executable,
                                   "--shell", "bash", "--host-version", VERSION])
        self.assertEqual(rc, 0)
        hooks = json.loads(out)["hooks"]
        (bash_group,) = [g for g in hooks["PostToolUse"] if g.get("matcher") == "Bash"]
        h = bash_group["hooks"][0]
        self.assertNotIn("async", h)
        self.assertTrue(h["command"].endswith("post-tool-use %s || true" % VERSION))
        self.assertNotIn("Bash", [g for g in hooks["PostToolUse"]
                                  if g["hooks"][0]["command"].endswith("record || true")][0][
                                      "matcher"])
        self.assertTrue(hooks["PostToolBatch"][0]["hooks"][0]["async"])
        self.assertIn("PostToolUseFailure", hooks)


class TestLiveSmokeChecks(unittest.TestCase):
    """The nightly smoke's assertions on synthetic transcripts (no session run)."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import live_smoke_claude
        self.ls = live_smoke_claude

    def line(self, text):
        return json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": text}]}})

    def test_check_compress(self):
        import hashlib
        masked = self.ls.COMPRESS_SCENARIOS[1]
        raw = ("\n".join(self.ls.PASSING) + "\ntest_fail_a\ntest_fail_b\n").encode()
        rid = hashlib.sha256(raw).hexdigest()[:16]
        good = [self.line("[tokenme: 60 PASSED lines elided L1-60]\nFAILED test_fail_a\n"
                          "FAILED test_fail_b\n[tokenme: recall %s --lines A:B]" % rid)]
        events = [{"measurement_status": "transform_pending",
                   "metadata": {"recall_id": rid}}, {"measurement_status": "measured"}]
        self.assertEqual(self.ls.check_compress(masked, good, events, lambda r: raw), [])
        self.assertTrue(self.ls.check_compress(masked, good, events, lambda r: b"other"))
        self.assertTrue(self.ls.check_compress(masked, [self.line("raw")], events))
        exit1 = self.ls.COMPRESS_SCENARIOS[2]
        skip = [{"metadata": {"compress_skip": "skipped_failure_event"}}]
        self.assertEqual(self.ls.check_compress(exit1, [self.line("raw")], skip), [])
        self.assertTrue(self.ls.check_compress(exit1, good, skip))

    def test_refuses_before_the_gate(self):
        with self.assertRaises(SystemExit):
            self.ls.run_compress(host_version=VERSION)


if __name__ == "__main__":
    unittest.main()
