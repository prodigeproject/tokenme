"""P0-1: black-box @regression tests for TM-02, 03, 10, 14, 15, 25, 26 and 28.

scripts/regression_proof.py runs every @regression test against the v0.1.0
tree and needs it to fail there with AssertionError. The detailed tests for
these findings (e2e/test_hook_commands.py, test_cli_io.py,
test_concurrency.py, test_review_fixes.py, test_tracker_safety.py) import
modules v0.1.0 did not have (_hook, _io, _lock), so they cannot reach an
assertion on the old tree. The tests here only drive the CLI, the hook
scripts and tracker.record(), which both trees have, so the job proves each
finding on behaviour (review fix). They are also meant to be platform
independent: the regression-proof job runs on Linux.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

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

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from tokenme import tracker  # noqa: E402
from _support import regression, without_cache_notice  # noqa: E402

HOOKS = ROOT / "hooks"
FIX = ROOT / "tests" / "fixtures" / "io"
EMOJI = "\U0001F4DD"
_SCRUB = ("TOKENME_SESSION", "TOKENME_DISABLE", "TOKENME_DEBUG", "TOKENME_DIR",
          "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "TERM_SESSION_ID",
          "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONSTARTUP", "PYTHONHOME")


class _Sandbox(unittest.TestCase):
    """A temp TOKENME_HOME/HOME per test; children get a scrubbed env."""

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tm-blackbox-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.home = self.base / "tokenme-home"
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
        for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            d = self.base / var.lower()
            d.mkdir()
            env[var] = str(d)
        env["TOKENME_HOME"] = str(self.home)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.env = env
        patch = mock.patch.dict(os.environ)     # restored after the test
        patch.start()
        self.addCleanup(patch.stop)
        for k in _SCRUB:
            os.environ.pop(k, None)
        os.environ["TOKENME_HOME"] = str(self.home)

    def cli(self, *args, stdin=None, env=None, timeout=120):
        return subprocess.run([sys.executable, "-m", "tokenme"] + [str(a) for a in args],
                              input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=str(self.base), env=env or self.env, timeout=timeout)

    def hook(self, script, data, env=None, timeout=60):
        return subprocess.run([sys.executable, str(HOOKS / script)], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=str(self.base), env=env or self.env, timeout=timeout)

    def session_files(self):
        d = self.home / "sessions"
        return sorted(p.name for p in d.glob("*.jsonl")) if d.is_dir() else []


class TestHooksBlackBox(_Sandbox):

    @regression("TM-02")
    def test_tm02_hook_with_open_stdin_exits_zero_promptly(self):
        # A host that never closes stdin used to block the hook forever
        # (sys.stdin.read()), stalling the session.
        for script in ("hook_record.py", "hook_response.py"):
            proc = subprocess.Popen([sys.executable, str(HOOKS / script)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, cwd=str(self.base),
                                    env=self.env)
            proc.stdin.write(b'{"session_id": "tm02", "tool_name": "Bash"')
            proc.stdin.flush()
            # wait(), not communicate(): communicate() would close stdin.
            try:
                proc.wait(timeout=15)
                timed_out = False
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                timed_out = True
            try:
                proc.stdin.close()
            except OSError:
                pass
            out = proc.stdout.read()
            proc.stdout.close()
            proc.stderr.close()
            self.assertFalse(timed_out, "%s still running 15 s after a payload "
                                        "with open stdin" % script)
            self.assertEqual((proc.returncode, out), (0, b""), script)

    @regression("TM-03")
    def test_tm03_payload_session_id_names_the_session_file(self):
        for sid in ("sess-A", "sess-B"):
            data = json.dumps({"session_id": sid, "tool_name": "Bash",
                               "tool_response": "hello world output",
                               "last_assistant_message": "hello"}).encode("utf-8")
            for script in ("hook_record.py", "hook_response.py"):
                r = self.hook(script, data)
                self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.session_files(), ["sess-A.jsonl", "sess-B.jsonl"])

    @regression("TM-26")
    def test_tm26_hooks_do_not_import_tiktoken(self):
        # A stand-in tiktoken that leaves a marker when imported.
        fake = self.base / "fake-site"
        (fake / "tiktoken").mkdir(parents=True)
        marker = self.base / "tiktoken-imported"
        (fake / "tiktoken" / "__init__.py").write_text(
            "open(%r, 'w').close()\n"
            "def get_encoding(name):\n"
            "    raise RuntimeError('no BPE in tests')\n" % str(marker), encoding="utf-8")
        env = dict(self.env, PYTHONPATH=os.pathsep.join([str(fake), str(ROOT)]))
        data = json.dumps({"session_id": "tm26", "tool_name": "Bash",
                           "tool_response": "café out",
                           "last_assistant_message": "done"}).encode("utf-8")
        for script in ("hook_record.py", "hook_response.py"):
            r = self.hook(script, data, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.session_files(), ["tm26.jsonl"])
        self.assertFalse(marker.exists(), "a hook imported tiktoken")


class TestCliBlackBox(_Sandbox):

    def _cp1252_env(self):
        # The Windows ANSI code page for a piped stream, on any OS.
        return dict(self.env, PYTHONIOENCODING="cp1252")

    @regression("TM-10")
    def test_tm10_quality_emoji_on_cp1252_pipe(self):
        r = self.cli("quality", "--diff", FIX / "emoji.diff", env=self._cp1252_env())
        stderr = r.stderr.decode("utf-8", "replace")
        self.assertNotIn("Traceback", stderr)
        self.assertEqual(r.returncode, 1, stderr)
        self.assertIn(EMOJI.encode("utf-8"), r.stdout)

    @regression("TM-10")
    def test_tm10_count_utf8_stdin_on_cp1252_console(self):
        r = self.cli("count", "-", stdin=("café " + EMOJI).encode("utf-8"),
                     env=self._cp1252_env())
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertEqual(without_cache_notice(r.stderr), b"")

    @regression("TM-28")
    def test_tm28_utf16le_log_matches_utf8(self):
        a = self.cli("provider-usage", FIX / "codex_usage_utf8.jsonl", "--json")
        b = self.cli("provider-usage", FIX / "codex_usage_utf16le.jsonl", "--json")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 0, b.stderr.decode("utf-8", "replace"))
        self.assertEqual(json.loads(b.stdout.decode("utf-8"))["total_tokens"],
                         json.loads(a.stdout.decode("utf-8"))["total_tokens"])

    @regression("TM-15")
    def test_tm15_report_survives_corrupt_lines(self):
        r = self.cli("record", "--kept-tokens", "5", "--session", "tm15", "--quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        path = self.home / "sessions" / "tm15.jsonl"
        with open(str(path), "ab") as fh:
            fh.write(b"\xff\xfe not utf-8\n")
            fh.write(b'{"torn": \n')
        r = self.cli("report", "--session", "tm15", "--json")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        rep = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual(rep["total"]["corrupt_lines"], 2)
        r = self.cli("sessions")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))


class TestLockBlackBox(_Sandbox):

    @regression("TM-14")
    def test_tm14_leftover_lock_file_adds_no_delay(self):
        # v0.1.0 waited 3 s on any fresh <sid>.lock and then appended without
        # a lock; an OS lock on the file makes a leftover one harmless.
        tracker.record(kind="tool_call", kept_tokens=1, session="tm14")
        lock = self.home / "sessions" / "tm14.lock"
        lock.write_text("12345", encoding="utf-8")
        t0 = time.monotonic()
        for _ in range(3):
            tracker.record(kind="tool_call", kept_tokens=1, session="tm14")
        secs = time.monotonic() - t0
        self.assertLess(secs, 2.0)
        self.assertEqual(len(tracker.load_session("tm14")), 4)


class TestPackagingBlackBox(_Sandbox):

    @regression("TM-25")
    def test_tm25_wheel_ships_hooks_skill_and_doctor(self):
        """TM-25: the package ships the hook entry point, hooks.json and the
        skill, and `tokenme doctor` checks the wiring (v0.1.0: tokenme/ only)."""
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"tokenme.hooks"', text)
        self.assertRegex(text, r'"share/tokenme/hooks"\s*=\s*\["hooks/hooks.json"\]')
        self.assertRegex(text, r'\["skills/tokenme/SKILL.md"\]')
        self.assertTrue((ROOT / "tokenme" / "hooks" / "entry.py").is_file())
        proc = self.cli("doctor", "--json", "--project", self.base)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertIn("legacy_entries", proc.stdout.decode("utf-8"))

    @regression("TM-25")
    def test_tm25_site_packages_module_does_not_shadow_stdlib(self):
        """In a wheel install the package root is site-packages; a stray
        top-level pathlib.py there must not replace the stdlib in the hook."""
        from _support import sandbox_env
        site = pathlib.Path(self.base) / "site"
        shutil.copytree(str(ROOT / "tokenme"), str(site / "tokenme"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        marker = pathlib.Path(self.base) / "shadowed.txt"
        (site / "pathlib.py").write_text(
            "open(%r, 'w').write('shadowed')\nraise ImportError('shadow')\n"
            % str(marker), encoding="utf-8")
        env = sandbox_env(pathlib.Path(self.base) / "env")
        env.pop("PYTHONPATH", None)
        payload = {"hook_event_name": "PostToolUse", "session_id": "tm25shadow",
                   "tool_name": "Bash", "tool_response": {"stdout": "hi", "stderr": ""}}
        proc = subprocess.run(
            [sys.executable, "-S", str(site / "tokenme" / "hooks" / "entry.py"), "record"],
            input=json.dumps(payload).encode("utf-8"), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, cwd=str(self.base), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(marker.exists(), "site-packages pathlib.py shadowed the stdlib")
        sessions = pathlib.Path(env["TOKENME_HOME"]) / "sessions"
        self.assertTrue(sessions.is_dir() and any(sessions.iterdir()),
                        "the hook recorded nothing")


if __name__ == "__main__":
    unittest.main()
