"""The PreToolUse wrapper (tokenme/compress/prewrap.py, entry.py pre-tool-use / run).

A failing pytest or cargo test run reaches Claude Code on PostToolUseFailure,
which no hook can rewrite; the wrapper compresses that output by running the
command itself. These tests pin: which commands are wrapped, that the hook
never returns a permissionDecision and keeps every other tool_input field,
that the wrapper keeps the exit code and stderr, compresses failing output,
stores raw for recall, and falls back to raw on any doubt.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from ._compsupport import HomeMixin

from tokenme import hostcaps  # noqa: E402
from tokenme.compress import policy_state, prewrap, recall  # noqa: E402
from tokenme.hooks import entry  # noqa: E402

ENV_ON = {"TOKENME_COMPRESS": "bash", prewrap.ENV_PRE: "1"}


def _pytest_python():
    """An interpreter that has pytest: this one, else the one on PATH."""
    import importlib.util
    import shutil
    if importlib.util.find_spec("pytest") is not None:
        return sys.executable
    for name in ("python3", "python"):
        exe = shutil.which(name)
        if exe and subprocess.run([exe, "-c", "import pytest"],
                                  capture_output=True).returncode == 0:
            return exe
    return None


PYTEST_PY = _pytest_python()


class WrappableTest(unittest.TestCase):

    def test_plain_test_commands_are_wrapped(self):
        for cmd in ("pytest", "pytest -v tests", "python -m pytest -q tests/unit",
                    "py.test -x", "cargo test", "cargo test --lib -p core",
                    "python3 -m pytest -k test_parse_ok tests/test_x.py",
                    # other test runners and compiler/linter checks
                    "npm test", "npm run test:unit", "go test ./...", "npx jest --ci",
                    "npx vitest run", "npx tsc --noEmit", "npx eslint src", "mypy pkg",
                    "python -m mypy src", "ruff check .", "pnpm typecheck", "uv run pyright"):
            with self.subTest(cmd=cmd):
                self.assertTrue(prewrap.wrappable(cmd))

    def test_only_known_programs_are_wrapped(self):
        # a script path or a build tool's test target is a test run too, but
        # the wrapper could not start it the way a shell would
        for cmd in ("./run_tests.sh", "bash run_tests.sh", "make test", "tox",
                    "npm run build", "ruff format .", "go build ./...", "node test.js"):
            with self.subTest(cmd=cmd):
                self.assertFalse(prewrap.wrappable(cmd))

    def test_allow_rules_match_the_rewrite(self):
        rules = prewrap.allow_rules(r"C:\Py\python.exe", "/x/tokenme/hooks/entry.py", ("pytest",))
        self.assertEqual(rules, [
            "Bash('C:/Py/python.exe' -S '/x/tokenme/hooks/entry.py' run -- pytest:*)",
            "Bash('C:/Py/python.exe' -S '/x/tokenme/hooks/entry.py' run --merge -- pytest:*)"])
        for cmd in ("pytest -v", "cd x && pytest -q 2>&1"):
            new = prewrap.rewrite(cmd, r"C:\Py\python.exe", "/x/tokenme/hooks/entry.py")
            core = new.split(" && ")[-1]
            self.assertTrue(any(core.startswith(r[5:-3]) for r in rules), core)

    def test_anything_with_shell_syntax_or_another_kind_is_not(self):
        for cmd in ("pytest | tail -5", "pytest > out.txt", "pytest && echo ok",
                    "pytest; ls", "pytest $(cat args)", "pytest `x`", "pytest 'a b'",
                    'pytest "a b"', "pytest tests/*.py", "pytest -k 'not slow'",
                    "FOO=1 pytest", "cd x && pytest | tail", "pytest\nrm -rf /", "pytest ~",
                    "git log", "ls -la", "", "   ", "tokenme run -- pytest",
                    "pytest " + "a" * 1200, "pytest #x", "pytest (x)", "pytest !x"):
            with self.subTest(cmd=cmd):
                self.assertFalse(prewrap.wrappable(cmd))

    def test_claude_code_frame_is_kept_byte_for_byte(self):
        cmd = 'cd "C:\\Users\\dev\\ws" && python -m pytest -v test_calc.py 2>&1'
        self.assertEqual(prewrap.split(cmd), ('cd "C:\\Users\\dev\\ws" && ',
                                              "python -m pytest -v test_calc.py", " 2>&1"))
        self.assertEqual(prewrap.rewrite(cmd, "/py", "/e.py"),
                         'cd "C:\\Users\\dev\\ws" && ' + "'/py' -S '/e.py' run --merge -- "
                         "python -m pytest -v test_calc.py 2>&1")
        self.assertEqual(prewrap.rewrite("cd /tmp/x && cargo test", "/py", "/e.py"),
                         "cd /tmp/x && '/py' -S '/e.py' run -- cargo test")
        self.assertEqual(prewrap.rewrite("cd 'C:/a b' && pytest -x", "/py", "/e.py"),
                         "cd 'C:/a b' && '/py' -S '/e.py' run -- pytest -x")

    def test_only_that_frame(self):
        for cmd in ('cd "$HOME" && pytest', "cd `pwd` && pytest", "cd x && pytest | tail",
                    "cd x; pytest", 'cd "a" && cd b && pytest', "pytest 2>&1 | head",
                    "cd x && pytest 2>err.txt", "cd x || pytest", "cd x && pytest 2>&1 2>&1",
                    "cd x && make test 2>&1"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(prewrap.split(cmd))

    def test_rewrite_quotes_the_interpreter_and_script(self):
        new = prewrap.rewrite("pytest  -v   tests", r"C:\Py 3\python.exe", "/x/it's/entry.py")
        self.assertEqual(new, "'C:/Py 3/python.exe' -S '/x/it'\\''s/entry.py' run -- "
                              "pytest -v tests")
        self.assertIsNone(prewrap.rewrite("pytest | tail", "/py", "/e.py"))


class PreToolUseHookTest(HomeMixin, unittest.TestCase):

    def payload(self, command="pytest -v", **extra):
        ti = {"command": command, "description": "run the tests", "timeout": 120000}
        ti.update(extra)
        return {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                "tool_input": ti}

    def hook(self, payload, env=ENV_ON, gate=True, version=hostcaps.MIN_HOST_VERSION):
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(policy_state, "offline_gate_passed", return_value=gate):
            return entry.pre_tool_use(payload, version, python="/py", entry="/e.py")

    def test_rewrites_with_updated_input_only(self):
        out = json.loads(self.hook(self.payload()))
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertNotIn("permissionDecision", hso)
        self.assertNotIn("permissionDecisionReason", hso)
        self.assertEqual(hso["updatedInput"], {"command": "'/py' -S '/e.py' run -- pytest -v",
                                               "description": "run the tests",
                                               "timeout": 120000})

    def test_off_unless_every_switch_is_on(self):
        p = self.payload()
        self.assertEqual(self.hook(p, env={"TOKENME_COMPRESS": "bash", prewrap.ENV_PRE: ""}),
                         b"")
        self.assertEqual(self.hook(p, env={"TOKENME_COMPRESS": "", prewrap.ENV_PRE: "1"}), b"")
        self.assertEqual(self.hook(p, gate=False), b"")
        self.assertEqual(self.hook(p, version="2.0.0"), b"")
        self.assertEqual(self.hook(p, version=None), b"")

    def test_leaves_other_calls_alone(self):
        self.assertEqual(self.hook(self.payload("pytest | tail")), b"")
        self.assertEqual(self.hook(self.payload("git log -5")), b"")
        self.assertEqual(self.hook(self.payload(run_in_background=True)), b"")
        self.assertEqual(self.hook(dict(self.payload(), tool_name="Read")), b"")
        self.assertEqual(self.hook({"tool_name": "Bash", "tool_input": "pytest"}), b"")
        self.assertEqual(self.hook(None), b"")


FAILING_SUITE = '''
def f(x):
    return x * 2 if x not in (13, 29) else x * 2 + 1
''' + "".join("\ndef test_double_%02d():\n    assert f(%d) == %d\n" % (i, i, 2 * i)
              for i in range(60))


class WrapperRunTest(HomeMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.ws = tempfile.mkdtemp()
        with open(os.path.join(self.ws, "test_calc.py"), "w", encoding="utf-8") as fh:
            fh.write(FAILING_SUITE)

    def run_wrapper(self, argv, gate=True):
        out, err = io.BytesIO(), io.BytesIO()
        cwd = os.getcwd()
        os.chdir(self.ws)
        try:
            with mock.patch.object(policy_state, "offline_gate_passed", return_value=gate):
                code = prewrap.run(argv, out=out, err=err)
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), err.getvalue()

    def pytest_argv(self):
        if PYTEST_PY is None:
            self.skipTest("no interpreter with pytest")
        return [PYTEST_PY, "-m", "pytest", "-v", "-p", "no:cacheprovider", "test_calc.py"]

    def test_failing_run_is_compressed_keeps_exit_code_and_recalls_raw(self):
        code, out, _ = self.run_wrapper(self.pytest_argv())
        self.assertEqual(code, 1)
        text = out.decode("utf-8")
        self.assertIn("[tokenme:", text)
        for name in ("test_double_13", "test_double_29"):
            self.assertIn(name, text)
        self.assertIn("2 failed, 58 passed", text)
        self.assertNotIn("test_double_05 PASSED", text)
        rid = text.rsplit("recall ", 1)[1].split()[0]
        raw = recall.read(rid, home=self.home)
        self.assertIn(b"test_double_05 PASSED", raw)
        self.assertGreater(len(raw), 2 * len(out))

    def test_gate_closed_prints_raw(self):
        code, out, _ = self.run_wrapper(self.pytest_argv(), gate=False)
        self.assertEqual(code, 1)
        self.assertIn(b"test_double_05 PASSED", out)
        self.assertNotIn(b"[tokenme:", out)

    def test_merge_puts_stderr_into_the_stream(self):
        prog = ("import sys; print('out'); sys.stdout.flush(); "
                "sys.stderr.write('err\\n'); sys.exit(4)")
        out, err = io.BytesIO(), io.BytesIO()
        with mock.patch.object(policy_state, "offline_gate_passed", return_value=True):
            code = prewrap.run([sys.executable, "-c", prog], out=out, err=err, merge=True)
        self.assertEqual(code, 4)
        self.assertEqual(out.getvalue().replace(b"\r\n", b"\n"), b"out\nerr\n")
        self.assertEqual(err.getvalue(), b"")

    def test_stderr_passes_through_and_exit_code_kept(self):
        prog = "import sys; sys.stderr.write('warn: x\\n'); print('hello'); sys.exit(3)"
        code, out, err = self.run_wrapper([sys.executable, "-c", prog])
        self.assertEqual(code, 3)
        self.assertEqual(out.replace(b"\r\n", b"\n"), b"hello\n")
        self.assertEqual(err.replace(b"\r\n", b"\n"), b"warn: x\n")

    def test_missing_program_is_127(self):
        code, out, err = self.run_wrapper(["definitely-not-a-program-xyz"])
        self.assertEqual(code, 127)
        self.assertEqual(out, b"")
        self.assertIn(b"definitely-not-a-program-xyz", err)

    def test_entry_script_run_mode_end_to_end(self):
        script = os.path.abspath(entry.__file__)
        env = dict(os.environ, TOKENME_HOME=self.home)
        p = subprocess.run([sys.executable, "-S", script, "run", "--"] + self.pytest_argv(),
                           cwd=self.ws, env=env, capture_output=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"2 failed, 58 passed", p.stdout)
        # the shipped gate flag is passed=false, so the shipped wrapper prints raw
        self.assertEqual(policy_state.offline_gate_passed(), False)
        self.assertIn(b"test_double_05 PASSED", p.stdout)


class PrintHooksTest(unittest.TestCase):

    def test_pre_entry_only_with_both_flags(self):
        from tokenme import cli
        with_pre = cli.hook_config("claude-code", "bash", sys.executable,
                                   compress_version=hostcaps.MIN_HOST_VERSION,
                                   compress_pre=True)["hooks"]
        pre = with_pre["PreToolUse"][0]
        self.assertEqual(pre["matcher"], "Bash")
        self.assertIn("pre-tool-use %s" % hostcaps.MIN_HOST_VERSION, pre["hooks"][0]["command"])
        self.assertNotIn("async", pre["hooks"][0])
        without = cli.hook_config("claude-code", "bash", sys.executable,
                                  compress_version=hostcaps.MIN_HOST_VERSION)["hooks"]
        self.assertNotIn("PreToolUse", without)
        plain = cli.hook_config("claude-code", "bash", sys.executable, compress_pre=True)
        self.assertNotIn("PreToolUse", plain["hooks"])

    def test_cli_rejects_pre_without_compress(self):
        from _support import run_cli
        proc = run_cli(["print-hooks", "--compress-pre"], tempfile.mkdtemp())
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn(b"--compress-pre needs --compress", proc.stderr)


if __name__ == "__main__":
    unittest.main()
