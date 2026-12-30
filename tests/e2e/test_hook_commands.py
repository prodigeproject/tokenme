"""P0-5: hooks that can never break or stall a session, plus a kill switch.

Regression ids: TM-02 (hook commands break under PowerShell / exit non-zero),
TM-03 (payload session_id ignored), TM-26 (tiktoken loaded per hook call).

Every `tokenme print-hooks` command is run through the shell it targets:
`bash -c` for bash commands, and on Windows `powershell -NoProfile -Command`
(plus `pwsh -Command` when installed) for PowerShell commands. Shells that are
missing are skipped. TOKENME_STRESS=1 runs the full 2,000-payload fuzz per
shell; the always-on fuzz is smaller.
Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import pathlib
import random
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from tokenme import _hook, cli, tracker  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from _support import find_bash  # noqa: E402

HOOKS = ROOT / "hooks"
SCRIPTS = ("hook_record.py", "hook_response.py")
SCHEMA_DIR = ROOT / "tests" / "fixtures" / "schema"
WALL_LIMIT = 2.0
STRESS = os.environ.get("TOKENME_STRESS") == "1"
_SCRUB = ("TOKENME_SESSION", "TOKENME_DISABLE", "TOKENME_DEBUG",
          "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "TERM_SESSION_ID")
_FORBIDDEN_KEYS = ("command_win", "_note", "_comment", "setup")


def _runners():
    """{name: argv-prefix} for the shells available here."""
    out = {}
    bash = find_bash()       # skips the WSL bash.exe stubs on Windows
    if bash:
        out["bash"] = [bash, "-c"]
    if os.name == "nt":
        ps = shutil.which("powershell")
        if ps:
            out["powershell"] = [ps, "-NoProfile", "-Command"]
        pwsh = shutil.which("pwsh")
        if pwsh:
            out["pwsh"] = [pwsh, "-NoProfile", "-Command"]
    return out


RUNNERS = _runners()


def _targets(host, shell):
    """Runner names that execute a command built for (host, shell)."""
    if shell == "bash":
        return ["bash"]
    if host == "claude-code":
        return ["powershell", "pwsh"]      # host runs it with shell=powershell
    return ["bash", "powershell"]          # self-contained powershell call


def _listing(root):
    """Recursive (relative path, size, mtime_ns) listing of a directory."""
    rows = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.stat(p)
            rows.append((os.path.relpath(p, root), st.st_size, st.st_mtime_ns))
    return sorted(rows)


def _validate(instance, schema, path="$"):
    """Tiny JSON-schema subset validator (stdlib). Returns a list of errors."""
    errs = []
    types = {"object": dict, "array": list, "string": str, "boolean": bool}
    t = schema.get("type")
    if t == "number":
        if isinstance(instance, bool) or not isinstance(instance, (int, float)):
            return [f"{path}: expected number"]
    elif t and not isinstance(instance, types[t]):
        return [f"{path}: expected {t}"]
    if "enum" in schema and instance not in schema["enum"]:
        errs.append(f"{path}: {instance!r} not in enum")
    if "minimum" in schema and instance < schema["minimum"]:
        errs.append(f"{path}: below minimum")
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                errs.append(f"{path}: missing {key}")
        names = schema.get("propertyNames")
        extra = schema.get("additionalProperties", True)
        for key, value in instance.items():
            if names:
                errs += _validate(key, names, f"{path}.<{key}>")
            if key in props:
                errs += _validate(value, props[key], f"{path}.{key}")
            elif extra is False:
                errs.append(f"{path}: additional property {key!r}")
            elif isinstance(extra, dict):
                errs += _validate(value, extra, f"{path}.{key}")
    if isinstance(instance, list) and "items" in schema:
        for i, item in enumerate(instance):
            errs += _validate(item, schema["items"], f"{path}[{i}]")
    return errs


def _all_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_keys(v)


def _commands(cfg):
    for groups in cfg["hooks"].values():
        for group in groups:
            for handler in group["hooks"]:
                yield handler["command"]


class _HookCase(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-hooks-"))
        self.env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
        self.env["TOKENME_HOME"] = str(self.home)
        self._saved = {k: os.environ.get(k) for k in ("TOKENME_HOME",) + _SCRUB}
        for k in _SCRUB:
            os.environ.pop(k, None)
        os.environ["TOKENME_HOME"] = str(self.home)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.home, ignore_errors=True)

    def run_timed(self, argv, payload, close_stdin=True, tries=3):
        """run_argv, retried while over WALL_LIMIT (fastest run wins).

        A hang (the TM-02 failure) is over the limit every time; one slow
        PowerShell cold start under load (codex nests two) is not.
        """
        best = None
        for _ in range(tries):
            rc, out, secs = self.run_argv(argv, payload, close_stdin=close_stdin)
            if best is None or secs < best[2]:
                best = (rc, out, secs)
            if rc != 0 or out or secs < WALL_LIMIT:
                return rc, out, secs
        return best

    def run_argv(self, argv, payload, env=None, close_stdin=True):
        """Run argv with *payload* bytes on stdin; (rc, stdout, seconds).

        close_stdin=False leaves stdin open (never closed) until the process
        exits, as a host that forgets to close it would.
        """
        env = self.env if env is None else env
        t0 = time.monotonic()
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
        try:
            if payload:
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
            if close_stdin:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                return None, b"", time.monotonic() - t0
            elapsed = time.monotonic() - t0
            out = proc.stdout.read()
        finally:
            for f in (proc.stdin, proc.stdout, proc.stderr):
                with contextlib.suppress(OSError):
                    f.close()
        return proc.returncode, out, elapsed

    def run_hook(self, script, payload, env=None):
        return self.run_argv([sys.executable, str(HOOKS / script)], payload, env)


def _payload(session="sess-1", text="hello world output"):
    return json.dumps({"session_id": session, "tool_name": "Bash",
                       "tool_response": text,
                       "last_assistant_message": text}).encode("utf-8")


class TestHookCommandsTM02(_HookCase):
    """TM-02: every generated command exits 0, silent, < 2 s."""

    def _cases(self, cmd):
        py = sys.executable
        missing_py = os.path.join(str(self.home), "no-such-python.exe")
        missing_sc = os.path.join(str(self.home), "no-such-hook.py")

        def swap(old, new):
            # the command renders paths with / under bash, \ otherwise
            out = cmd.replace(old, new).replace(old.replace("\\", "/"),
                                                new.replace("\\", "/"))
            self.assertNotEqual(out, cmd)
            return out

        # print-hooks targets tokenme/hooks/entry.py since P1-2
        script = str(ROOT / "tokenme" / "hooks" / cli.HOOK_SCRIPT)
        return [
            ("valid", cmd, _payload("tm02-valid"), True),
            ("invalid-json", cmd, b"{not json", True),
            ("missing-script", swap(script, missing_sc), _payload(), True),
            ("missing-interpreter", swap(py, missing_py), _payload(), True),
            ("stdin-never-closed", cmd, _payload("tm02-open"), False),
        ]

    def test_tm02_every_command_exits_zero_silently(self):
        if not RUNNERS:
            self.skipTest("no bash or PowerShell available")
        ran = 0
        for host in ("claude-code", "codex"):
            for shell in ("bash", "powershell"):
                cfg = cli.hook_config(host, shell, sys.executable)
                cmd = cfg["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
                for runner in _targets(host, shell):
                    if runner not in RUNNERS:
                        continue
                    for name, c, data, close in self._cases(cmd):
                        with self.subTest(host=host, shell=shell, runner=runner,
                                          case=name):
                            rc, out, secs = self.run_timed(
                                RUNNERS[runner] + [c], data, close_stdin=close)
                            ran += 1
                            self.assertEqual(rc, 0)
                            self.assertEqual(out, b"")
                            self.assertLess(secs, WALL_LIMIT)
        if not ran:
            self.skipTest("no shell matched a generated command")
        # the valid payload really was recorded through the shells
        self.assertIn("tm02-valid", tracker.list_sessions())

    def test_tm02_response_hook_through_shells(self):
        """Stop/Write hook: exit 0 even when the payload is unusable."""
        if not RUNNERS:
            self.skipTest("no bash or PowerShell available")
        for shell in ("bash", "powershell"):
            cfg = cli.hook_config("claude-code", shell, sys.executable)
            cmd = cfg["hooks"]["Stop"][0]["hooks"][0]["command"]
            for runner in _targets("claude-code", shell):
                if runner not in RUNNERS:
                    continue
                for data in (_payload("tm02-stop"), b"\xff\xfe\x00garbage"):
                    with self.subTest(shell=shell, runner=runner, data=data[:8]):
                        rc, out, secs = self.run_timed(RUNNERS[runner] + [cmd], data)
                        self.assertEqual((rc, out), (0, b""))
                        self.assertLess(secs, WALL_LIMIT)

    def test_tm02_direct_hook_stdin_never_closed(self):
        for script in SCRIPTS:
            rc, out, secs = self.run_argv([sys.executable, str(HOOKS / script)],
                                          b'{"partial": ', close_stdin=False)
            self.assertEqual((rc, out), (0, b""))
            self.assertLess(secs, WALL_LIMIT)

    def test_tm02_oversized_payload_is_ignored(self):
        """More than the 8 MiB cap: nothing recorded, still exit 0."""
        big = json.dumps({"session_id": "tm02-big", "tool_name": "Bash",
                          "tool_response": "x" * (_hook.STDIN_CAP + 10)})
        rc, out, _ = self.run_hook("hook_record.py", big.encode("ascii"))
        self.assertEqual((rc, out), (0, b""))
        self.assertNotIn("tm02-big", tracker.list_sessions())


class TestPayloadSessionTM03(_HookCase):
    def test_tm03_payload_session_ids_make_separate_files(self):
        """TM-03: sess-A and sess-B land in two session files."""
        for script in SCRIPTS:
            for sid in ("sess-A", "sess-B"):
                rc, out, _ = self.run_hook(script, _payload(sid))
                self.assertEqual((rc, out), (0, b""))
        names = sorted(p.name for p in tracker.sessions_dir().glob("*.jsonl"))
        self.assertEqual(names, ["sess-A.jsonl", "sess-B.jsonl"])
        self.assertFalse(any(tracker.is_day_bucket(s)
                             for s in tracker.list_sessions()))
        self.assertEqual(len(tracker.load_session("sess-A")), 2)

    def test_tm03_falls_back_to_claude_code_session_id(self):
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="cc-env-1")
        payload = json.dumps({"tool_name": "Bash", "tool_response": "out"})
        rc, _, _ = self.run_hook("hook_record.py", payload.encode(), env=env)
        self.assertEqual(rc, 0)
        self.assertEqual(tracker.list_sessions(), ["cc-env-1"])


class TestKillSwitch(_HookCase):
    def test_kill_switch(self):
        """TOKENME_DISABLE=1: exit 0, no stdout, TOKENME_HOME unchanged."""
        (self.home / "marker.txt").write_text("keep", encoding="utf-8")
        before = _listing(self.home)
        env = dict(self.env, TOKENME_DISABLE="1")
        for script in SCRIPTS:
            rc, out, _ = self.run_hook(script, _payload("killed"), env=env)
            self.assertEqual((rc, out), (0, b""))
        for shell in ("bash", "powershell"):
            cfg = cli.hook_config("claude-code", shell, sys.executable)
            for runner in _targets("claude-code", shell):
                if runner not in RUNNERS:
                    continue
                for cmd in set(_commands(cfg)):
                    rc, out, _ = self.run_argv(RUNNERS[runner] + [cmd],
                                               _payload("killed"), env=env)
                    self.assertEqual((rc, out), (0, b""))
        self.assertEqual(_listing(self.home), before)
        self.assertTrue(_hook.disabled({"TOKENME_DISABLE": "1"}))
        self.assertFalse(_hook.disabled({"TOKENME_DISABLE": "0"}))


class TestNoLauncherAlias(_HookCase):
    def test_no_launcher_alias(self):
        """Commands embed an existing absolute interpreter; no py -3/python3."""
        bare = re.compile(r"(^|[\s\"'&;|])python3?(\.exe)?([\s\"';|]|$)")
        for host in ("claude-code", "codex"):
            for shell in ("bash", "powershell"):
                cfg = cli.hook_config(host, shell, sys.executable)
                for cmd in _commands(cfg):
                    with self.subTest(host=host, shell=shell):
                        rendered = (sys.executable.replace("\\", "/")
                                    if shell == "bash" else sys.executable)
                        self.assertIn(rendered, cmd)
                        self.assertTrue(os.path.isabs(sys.executable))
                        self.assertTrue(os.path.isfile(sys.executable))
                        self.assertNotIn("py -3", cmd)
                        self.assertIsNone(bare.search(cmd), cmd)
                        self.assertNotIn("windowsapps", cmd.lower())

    def test_interpreter_check_rejects_aliases(self):
        bad = ["python3", "py", "", os.path.join(str(self.home), "nope.exe")]
        if os.name == "nt":
            bad += [r"C:\Windows\py.exe",
                    r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python3.exe"]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    cli.check_interpreter(value)
        self.assertEqual(cli.check_interpreter(sys.executable),
                         os.path.abspath(sys.executable))

    def test_print_hooks_cli(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(err):
            rc = cli.main(["print-hooks", "--host", "claude-code",
                           "--shell", "powershell"])
        self.assertEqual(rc, 0)
        cfg = json.loads(out.getvalue())
        handler = cfg["hooks"]["PostToolUse"][0]["hooks"][0]
        self.assertEqual(handler["shell"], "powershell")
        self.assertTrue(handler["async"])
        self.assertEqual(handler["timeout"], 5)
        self.assertTrue(handler["command"].endswith("; exit 0"))
        self.assertIn("nothing was written", err.getvalue())
        self.assertEqual(list(self.home.iterdir()), [])   # writes nothing
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["print-hooks", "--python", "python3"]), 2)
            self.assertEqual(cli.main(["print-hooks", "--hooks-dir",
                                       str(self.home)]), 2)


class TestSchema(unittest.TestCase):
    def _schemas(self):
        subset = json.loads((SCHEMA_DIR / "claude-code-hooks.subset.schema.json")
                            .read_text(encoding="utf-8"))
        return subset

    def _docs(self):
        docs = [("hooks.json", json.loads((HOOKS / "hooks.json")
                                          .read_text(encoding="utf-8")))]
        for shell in ("bash", "powershell"):
            docs.append((f"print-hooks/{shell}",
                         cli.hook_config("claude-code", shell, sys.executable)))
        return docs

    def test_hooks_json_and_print_hooks_validate(self):
        schema = self._schemas()
        for name, doc in self._docs():
            with self.subTest(doc=name):
                self.assertEqual(_validate(doc, schema), [])
                keys = set(_all_keys(doc))
                for bad in _FORBIDDEN_KEYS:
                    self.assertNotIn(bad, keys)
        text = (HOOKS / "hooks.json").read_text(encoding="utf-8")
        for bad in _FORBIDDEN_KEYS:
            self.assertNotIn(f'"{bad}"', text)

    def test_validator_rejects_old_shape(self):
        old = {"hooks": {"Stop": [{"_note": "x", "hooks": [
            {"type": "command", "command": "c", "command_win": "d"}]}]}}
        self.assertEqual(len(_validate(old, self._schemas())), 2)

    def test_vendored_schemastore_schema(self):
        # The ci.yml `hook-schema` job fetches the SchemaStore file and sets
        # TOKENME_REQUIRE_SCHEMASTORE=1, so a missing file or jsonschema
        # fails there instead of skipping (review fix). Elsewhere: skip.
        required = os.environ.get("TOKENME_REQUIRE_SCHEMASTORE") == "1"
        vendored = SCHEMA_DIR / "claude-code-settings.schema.json"
        if not vendored.exists():
            if required:
                self.fail("TOKENME_REQUIRE_SCHEMASTORE=1 but %s is missing" % vendored)
            self.skipTest("SchemaStore schema not present (the hook-schema CI job fetches it)")
        try:
            import jsonschema  # type: ignore
        except ImportError:
            if required:
                self.fail("TOKENME_REQUIRE_SCHEMASTORE=1 but jsonschema is not installed")
            self.skipTest("jsonschema not installed (CI-only dev dependency)")
        schema = json.loads(vendored.read_text(encoding="utf-8"))
        for _, doc in self._docs():
            jsonschema.validate(doc, schema)


class TestSchemaRequired(unittest.TestCase):
    def test_required_schema_missing_fails_instead_of_skipping(self):
        mod = sys.modules[TestSchema.__module__]
        with tempfile.TemporaryDirectory() as empty,                 mock.patch.object(mod, "SCHEMA_DIR", pathlib.Path(empty)),                 mock.patch.dict(os.environ, {"TOKENME_REQUIRE_SCHEMASTORE": "1"}):
            res = unittest.TestResult()
            TestSchema("test_vendored_schemastore_schema").run(res)
        self.assertEqual((len(res.failures), len(res.skipped)), (1, 0))
        with tempfile.TemporaryDirectory() as empty,                 mock.patch.object(mod, "SCHEMA_DIR", pathlib.Path(empty)),                 mock.patch.dict(os.environ, {"TOKENME_REQUIRE_SCHEMASTORE": "0"}):
            res = unittest.TestResult()
            TestSchema("test_vendored_schemastore_schema").run(res)
        self.assertEqual((len(res.failures), len(res.skipped)), (0, 1))


def _fuzz_payloads(rng, n):
    """Seeded hostile payloads as bytes."""
    words = ["Bash", "Write", "Edit", "Read", None, 7, [], {}, True, "\ud800"]
    out = []
    for i in range(n):
        kind = i % 8
        if kind == 0:     # invalid UTF-8
            out.append(bytes(rng.randrange(256) for _ in range(rng.randrange(1, 64))))
        elif kind == 1:   # deep nesting
            depth = rng.choice((50, 5000, 100000))
            out.append(b"[" * depth + b"]" * depth)
        elif kind == 2:   # wrong top-level types
            out.append(json.dumps(rng.choice([[], 1, "s", None, 1.5, True])).encode())
        elif kind == 3:   # wrong field types
            out.append(json.dumps({
                "session_id": rng.choice(words), "tool_name": rng.choice(words),
                "tool_response": rng.choice(words + ["ok"]),
                "tool_input": rng.choice(words),
                "raw_output_length": rng.choice([True, -5, 10 ** 30, "9", 3]),
                "last_assistant_message": rng.choice(words + [[{"text": 5}]]),
            }).encode("utf-8", "surrogatepass"))
        elif kind == 4:   # truncated JSON
            good = _payload("fz-%d" % i)
            out.append(good[:rng.randrange(1, len(good))])
        elif kind == 5:   # BOM / UTF-16
            out.append(rng.choice([b"\xef\xbb\xbf", b"\xff\xfe"]) + _payload("fz-bom"))
        elif kind == 6:   # big but under the cap
            out.append(_payload("fz-big", "y" * rng.randrange(1, 200000)))
        else:             # valid
            out.append(_payload(rng.choice(["fz-a", "fz-b", "../../x", "CON"])))
    return out


class TestFuzz(_HookCase):
    def test_fuzz_in_process(self):
        """Seeded fuzz of parse + handle: never raises, never prints."""
        rec = runpy.run_path(str(HOOKS / "hook_record.py"), run_name="fuzz_rec")
        resp = runpy.run_path(str(HOOKS / "hook_response.py"), run_name="fuzz_resp")
        rng = random.Random(20261103)
        n = 2000 if STRESS else 400
        for data in _fuzz_payloads(rng, n):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                try:
                    payload = _hook.parse_payload(data)
                except (ValueError, RecursionError):
                    payload = None          # rejected input: hook stays silent
                if payload is not None:
                    rec["handle"](payload)
                    resp["handle"](payload)
            self.assertEqual(out.getvalue(), "")

    def test_fuzz_through_shells(self):
        """Seeded payloads through each shell: exit 0, empty stdout."""
        if not RUNNERS:
            self.skipTest("no bash or PowerShell available")
        n = 2000 if STRESS else 8
        rng = random.Random(7)
        payloads = _fuzz_payloads(rng, n)
        payloads.append(b"z" * (10 * 1024 * 1024))       # a 10 MB string
        for shell in ("bash", "powershell"):
            cfg = cli.hook_config("claude-code", shell, sys.executable)
            cmds = sorted(set(_commands(cfg)))
            for runner in _targets("claude-code", shell):
                if runner not in RUNNERS:
                    continue
                for i, data in enumerate(payloads):
                    with self.subTest(runner=runner, i=i):
                        rc, out, _ = self.run_argv(
                            RUNNERS[runner] + [cmds[i % len(cmds)]], data)
                        self.assertEqual((rc, out), (0, b""))


class TestNoTiktoken(_HookCase):
    def test_tm26_hooks_never_load_tiktoken(self):
        """TM-26: heuristic '~est' with chars/bytes, no tiktoken."""
        code = (
            "import json, runpy, sys\n"
            "sys.path.insert(0, %r)\n"
            "for s in ('hook_record.py', 'hook_response.py'):\n"
            "    m = runpy.run_path(%r + '/' + s, run_name='t')\n"
            "    m['handle']({'session_id': 'tm26', 'tool_name': 'Bash',\n"
            "                 'tool_response': 'caf\\u00e9 out',\n"
            "                 'last_assistant_message': 'done'})\n"
            "print(json.dumps('tiktoken' in sys.modules))\n"
        ) % (str(ROOT), str(HOOKS).replace("\\", "/"))
        proc = subprocess.run([sys.executable, "-c", code], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), False)
        events = tracker.load_session("tm26")
        self.assertEqual(len(events), 2)
        tool = events[0]
        self.assertEqual(tool["method"], "~est")
        # P1-3 adds observed_by and per-channel sizes beside chars/bytes
        self.assertEqual({k: tool["metadata"][k] for k in ("chars", "bytes")},
                         {"chars": 8, "bytes": 9})
        self.assertEqual(tool["metadata"]["channels"], {"output": 8})


if __name__ == "__main__":
    unittest.main()
