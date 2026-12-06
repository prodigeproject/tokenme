"""Rollback (P4-3): the docs/ROLLBACK.md POSIX block works on a fixture install.

The block's `export`, `tokenme`, `cp` and `mv` lines run against a sandboxed
HOME whose ~/.claude/settings.json holds TokenMe hook entries (print-hooks
output, a v0.1.0 shim entry and the enabled plugin) next to a user hook.
Afterwards no TokenMe entry is active, the user hook and a backup remain,
and TOKENME_DISABLE (exported by the block) is honoured by the hook entry.
The `claude` and `pip` lines need a real host and a package index and are
skipped (not executed).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import cli, doctor  # noqa: E402
from _support import ROOT, run_cli, sandbox_env  # noqa: E402

DOC = ROOT / "docs" / "ROLLBACK.md"
ENTRY = ROOT / "tokenme" / "hooks" / "entry.py"
USER_HOOK = {"type": "command", "command": "echo user-hook"}


def posix_block():
    text = DOC.read_text(encoding="utf-8")
    m = re.search(r"<!-- rollback-posix BEGIN -->\s*```text\n(.*?)```", text, re.S)
    assert m, "docs/ROLLBACK.md has no rollback-posix block"
    return [ln.strip() for ln in m.group(1).splitlines() if ln.strip()]


class TestRollbackDoc(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-rollback-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.env = sandbox_env(self.base)
        self.home = pathlib.Path(self.env["HOME"])
        settings = cli.hook_config("claude-code", "bash", sys.executable, policy=True)
        settings["hooks"]["PostToolUse"].append(
            {"matcher": "Bash", "hooks": [dict(USER_HOOK)]})
        settings["hooks"]["Stop"].append(
            {"hooks": [{"type": "command",
                        "command": "python /opt/old/hooks/hook_record.py || true"}]})
        settings["enabledPlugins"] = {"tokenme@tokenme": True, "other@market": True}
        settings["model"] = "kept-as-is"
        self.settings = self.home / ".claude" / "settings.json"
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.original = json.dumps(settings, indent=2)
        self.settings.write_text(self.original, encoding="utf-8")
        self.assertGreater(doctor.active_entries(settings), 4)

    def _path(self, word):
        if word.startswith("~/"):
            return str(self.home / word[2:])
        return word

    def run_block(self):
        env, skipped = dict(self.env), []
        for line in posix_block():
            words = shlex.split(line)
            if words[0] == "export":
                k, _, v = words[1].partition("=")
                env[k] = v
            elif words[0] == "tokenme":
                args, out = words[1:], None
                if ">" in args:
                    i = args.index(">")
                    args, out = args[:i], self._path(args[i + 1])
                args = [self._path(a) for a in args]
                proc = subprocess.run([sys.executable, "-m", "tokenme"] + args,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=str(ROOT), env=env, timeout=120)
                self.assertEqual(proc.returncode, 0, (line, proc.stderr))
                if out:
                    with open(out, "wb") as f:
                        f.write(proc.stdout)
            elif words[0] == "cp":
                shutil.copyfile(self._path(words[1]), self._path(words[2]))
            elif words[0] == "mv":
                os.replace(self._path(words[1]), self._path(words[2]))
            elif words[0] in ("claude", "python"):
                skipped.append(line)        # needs a real host / package index
            else:
                self.fail("unexpected command in docs/ROLLBACK.md: %s" % line)
        return env, skipped

    def test_block_leaves_no_active_entry(self):
        env, skipped = self.run_block()
        self.assertEqual(len(skipped), 2, skipped)
        doc = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(doctor.active_entries(doc), 0)
        # the user's own hook, other plugins and keys are untouched
        self.assertIn(USER_HOOK, doc["hooks"]["PostToolUse"][0]["hooks"])
        self.assertEqual(doc["enabledPlugins"], {"tokenme@tokenme": False,
                                                 "other@market": True})
        self.assertEqual(doc["model"], "kept-as-is")
        self.assertEqual((self.home / ".claude" / "settings.json.bak")
                         .read_text(encoding="utf-8"), self.original)
        # doctor sees no TokenMe entry in that settings file either
        proc = run_cli(["doctor", "--json", "--settings", str(self.settings)], self.base,
                       cwd=str(self.base))
        report = json.loads(proc.stdout.decode("utf-8"))
        checks = {c["id"]: c for c in report["checks"]}
        self.assertEqual(checks["hook_config"]["data"]["tokenme_entries_in"], [])
        self.assertEqual(checks["legacy_entries"]["status"], "PASS")

    def test_kill_switch_from_the_block_is_honoured(self):
        env, _ = self.run_block()
        self.assertEqual(env.get("TOKENME_DISABLE"), "1")
        payload = {"hook_event_name": "PostToolUse", "session_id": "rb1",
                   "tool_name": "Bash", "tool_response": {"stdout": "x" * 400, "stderr": ""}}
        for mode in ("record", "session-start"):
            proc = subprocess.run([sys.executable, "-S", str(ENTRY), mode],
                                  input=json.dumps(payload).encode("utf-8"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=dict(env, TOKENME_POLICY="C2"), timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")
        sessions = pathlib.Path(env["TOKENME_HOME"]) / "sessions"
        self.assertFalse(sessions.exists() and any(sessions.iterdir()))

    def test_unhook_check_exit_codes(self):
        proc = run_cli(["unhook", "--check", str(self.settings)], self.base)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        proc = run_cli(["unhook", str(self.base / "missing.json")], self.base)
        self.assertEqual(proc.returncode, 2)


def powershell_block():
    text = DOC.read_text(encoding="utf-8")
    m = re.search(r"<!-- rollback-powershell BEGIN -->\s*```text\n(.*?)```", text, re.S)
    assert m, "docs/ROLLBACK.md has no rollback-powershell block"
    return [ln.strip() for ln in m.group(1).splitlines() if ln.strip()]


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"),
                     "Windows PowerShell only")
class TestRollbackPowerShell(TestRollbackDoc):
    """P4-3 review: the PowerShell block leaves a settings file without a
    UTF-8 BOM that a strict JSON parser (Node's JSON.parse) accepts."""

    def test_tm_p43_review_powershell_block_writes_no_bom(self):
        # a non-ASCII user hook survives the pipe as a \\u escape
        doc = json.loads(self.original)
        doc["hooks"]["PostToolUse"][0]["hooks"].append(
            {"type": "command", "command": "echo caf\u00e9"})
        self.original = json.dumps(doc, indent=2, ensure_ascii=False)
        self.settings.write_text(self.original, encoding="utf-8")
        home = str(self.home)
        script = ["$ErrorActionPreference = 'Stop'",
                  "function tokenme { & '%s' -m tokenme @args }" % sys.executable]
        skipped = []
        for line in powershell_block():
            if line.startswith(("[Environment]::", "claude ", "python ")):
                skipped.append(line)        # registry / real host / package index
                continue
            script.append(line.replace("$HOME", home))
        self.assertEqual(len(skipped), 3, skipped)
        env = dict(self.env, PYTHONPATH=str(ROOT))
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-Command", "\n".join(script)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=str(self.base), env=env, timeout=300)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        raw = self.settings.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), raw[:8])
        out = json.loads(raw.decode("utf-8"))        # strict: no utf-8-sig
        self.assertEqual(doctor.active_entries(out), 0)
        self.assertIn({"type": "command", "command": "echo caf\u00e9"},
                      out["hooks"]["PostToolUse"][0]["hooks"])
        self.assertEqual(out["enabledPlugins"], {"tokenme@tokenme": False,
                                                 "other@market": True})
        self.assertEqual((self.home / ".claude" / "settings.json.bak")
                         .read_text(encoding="utf-8"), self.original)


class TestUnhookPure(unittest.TestCase):

    def test_tm_p43_review_unhook_keeps_lookalike_user_hooks(self):
        """P4-3 review: a user hook whose command merely contains 'tokenme'
        is neither removed by unhook nor counted by --check."""
        own = [{"type": "command", "command": "bash ~/work/tokenmeter-dashboard/format.sh"},
               {"type": "command", "command": "bash ~/tokenme/format.sh"},
               {"type": "command", "command": "my-tokenme-lint --fix"}]
        doc = {"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": list(own)}]}}
        out, removed, _ = doctor.unhook(doc)
        self.assertEqual(removed, 0)
        self.assertEqual(out, doc)
        self.assertEqual(doctor.active_entries(doc), 0)
        # every command form TokenMe writes is still recognised
        forms = ["tokenme record --kind x", "python -m tokenme record",
                 "'/py' -S '/x/tokenme/hooks/entry.py' response",
                 "& 'C:\\py\\python.exe' -S 'C:\\x\\tokenme\\hooks\\entry.py' record; exit 0",
                 '"C:\\x\\Scripts\\tokenme.exe" record', "python /opt/old/hooks/hook_record.py",
                 "TOKENME_DIR=/x python /x/y.py"]
        for shell in ("bash", "powershell", "cmd"):
            cfg = cli.hook_config("claude-code", shell, sys.executable, policy=True)
            forms += [h["command"] for gs in cfg["hooks"].values() for g in gs
                      for h in g["hooks"]]
        with open(str(ROOT / "hooks" / "hooks.json"), encoding="utf-8") as f:
            plugin = json.load(f)
        forms += [h["command"] for gs in plugin["hooks"].values() for g in gs
                  for h in g["hooks"]]
        for cmd in forms:
            with self.subTest(cmd=cmd):
                self.assertEqual(doctor.active_entries(
                    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": cmd}]}]}}),
                    1)

    def test_tm_p43_review_unhook_prints_ascii(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "s.json"
            path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
                {"type": "command", "command": "echo caf\u00e9"}]}]}}, ensure_ascii=False),
                encoding="utf-8")
            proc = run_cli(["unhook", str(path)], pathlib.Path(tmp))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc.stdout.decode("ascii")
            self.assertEqual(json.loads(proc.stdout.decode("ascii"))["hooks"]["Stop"][0]
                             ["hooks"][0]["command"], "echo caf\u00e9")

    def test_unhook_drops_only_tokenme_handlers(self):
        doc = {"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "'/py' -S '/x/tokenme/hooks/entry.py' response"},
            dict(USER_HOOK)]}],
            "SessionStart": [{"hooks": [{"type": "command",
                                         "command": "tokenme record --kind x"}]}]}}
        out, removed, disabled = doctor.unhook(doc)
        self.assertEqual(removed, 2)
        self.assertEqual(disabled, 0)
        self.assertEqual(out, {"hooks": {"Stop": [{"hooks": [USER_HOOK]}]}})
        self.assertEqual(doc["hooks"]["Stop"][0]["hooks"][0]["type"], "command")  # pure

    def test_documented_switches_exist(self):
        text = DOC.read_text(encoding="utf-8")
        for needle in ("TOKENME_DISABLE=1", "tokenme unhook", "claude plugin disable",
                       'tokenme==0.4.*', "TOKENME_POLICY=off", "TOKENME_COMPRESS=off",
                       "TOKENME_CONTINUITY=0"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
