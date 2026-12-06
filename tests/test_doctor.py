"""P1-2: `tokenme doctor` (read-only) and `doctor --bundle` (redacted).

Every run is a subprocess in a sandbox (tests/_support.run_cli): HOME,
USERPROFILE, APPDATA, LOCALAPPDATA and TOKENME_HOME all point into a per-test
temp dir, so ~/.claude/settings.json here is a fixture, never the real one.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _support import run_cli  # noqa: E402
from tokenme import cli, doctor, hostcaps  # noqa: E402

# A v0.1.0-style hooks block (the shape hooks/hooks.json had at v0.1.0).
V010_HOOKS = {
    "PostToolUse": [
        {"matcher": "Bash|Read|Grep|Glob|mcp__.*",
         "hooks": [{"type": "command",
                    "command": "python3 \"${TOKENME_DIR:-$HOME/.tokenme-repo}"
                               "/hooks/hook_record.py\""}]},
        {"matcher": "Write|Edit|MultiEdit|NotebookEdit",
         "hooks": [{"type": "command",
                    "command": "python3 \"${TOKENME_DIR:-$HOME/.tokenme-repo}"
                               "/hooks/hook_response.py\""}]},
    ],
    "Stop": [{"hooks": [{"type": "command",
                         "command": "python3 \"${TOKENME_DIR:-$HOME/.tokenme-repo}"
                                    "/hooks/hook_response.py\""}]}],
}
OTHER_HOOK = {"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook claude"}]}


def _listing(root):
    rows = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.stat(p)
            rows.append((os.path.relpath(p, str(root)), st.st_size, st.st_mtime_ns))
    return sorted(rows)


class DoctorCase(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-doctor-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.project = self.base / "project"
        self.project.mkdir()
        self.user_home = self.base / ("userprofile" if os.name == "nt" else "home")

    def settings(self, doc, rel=(".claude", "settings.json"), base=None):
        p = (base or self.user_home).joinpath(*rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        return p

    def doctor(self, *args, env=None):
        proc = run_cli(["doctor", "--json", "--project", str(self.project)] + list(args),
                       self.base, env=env)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        return proc.returncode, json.loads(proc.stdout.decode("utf-8")), proc

    def check(self, report, cid):
        return next(c for c in report["checks"] if c["id"] == cid)


class TestDoctorFixtures(DoctorCase):

    def test_clean_env_exits_zero(self):
        rc, rep, _ = self.doctor()
        self.assertEqual(rc, 0, json.dumps(rep, indent=2))
        self.assertFalse(rep["fail"])
        self.assertEqual(self.check(rep, "legacy_entries")["status"], "PASS")

    def test_windowsapps_stub_fails_with_app_execution_alias(self):
        stub = self.base / "Microsoft" / "WindowsApps" / "python3.exe"
        stub.parent.mkdir(parents=True)
        stub.write_bytes(b"")
        rc, rep, _ = self.doctor(env={"TOKENME_PYTHON": str(stub)})
        self.assertEqual(rc, 1)
        c = self.check(rep, "interpreter")
        self.assertEqual(c["status"], "FAIL")
        self.assertIn("App Execution Alias", c["title"])
        self.assertIn("App Execution Alias", c["detail"])

    def test_tm25_v010_settings_plus_plugin_double_registration(self):
        """v0.1.0 settings entries + the plugin: FAIL legacy, WARN double."""
        self.settings({"hooks": V010_HOOKS, "enabledPlugins": {"tokenme@tokenme": True}})
        rc, rep, _ = self.doctor()
        self.assertEqual(rc, 1)
        legacy = self.check(rep, "legacy_entries")
        self.assertEqual(legacy["status"], "FAIL")
        self.assertEqual(len(legacy["remediation"]["remove"]), 3)
        dbl = self.check(rep, "double_registration")
        self.assertEqual(dbl["status"], "WARN")
        self.assertIn("double registration", dbl["title"])
        self.assertEqual([p["id"] for p in dbl["remediation"]["plugin"]], ["tokenme@tokenme"])
        removed = [r["entry"] for r in dbl["remediation"]["remove"]]
        self.assertIn(V010_HOOKS["Stop"][0], removed)
        # the text report prints both: the plugin and each settings entry
        proc = run_cli(["doctor", "--project", str(self.project)], self.base)
        text = proc.stdout.decode("utf-8")
        self.assertIn("plugin: tokenme@tokenme", text)
        self.assertIn("hooks.Stop[0]", text)
        self.assertIn("hook_record.py", text)

    def test_onedrive_home_warns(self):
        home = self.base / "Users" / "x" / "OneDrive - Contoso" / "tokenme"
        rc, rep, _ = self.doctor(env={"TOKENME_HOME": str(home)})
        self.assertEqual(rc, 0)
        c = self.check(rep, "tokenme_home")
        self.assertEqual(c["status"], "WARN")
        self.assertIn("cloud-synced", c["title"])

    def test_invalid_tokenme_entry_fails_schema(self):
        cfg = cli.hook_config("claude-code", "bash", cli.check_interpreter(sys.executable))
        cfg["hooks"]["Stop"][0]["hooks"][0]["command_win"] = "old"
        self.settings(cfg, (".claude", "settings.json"), self.project)
        rc, rep, _ = self.doctor()
        self.assertEqual(rc, 1)
        self.assertEqual(self.check(rep, "hook_config")["status"], "FAIL")

    def test_print_hooks_output_passes(self):
        cfg = cli.hook_config("claude-code", "bash", cli.check_interpreter(sys.executable))
        self.settings(cfg, (".claude", "settings.local.json"), self.project)
        rc, rep, _ = self.doctor()
        self.assertEqual(rc, 0, json.dumps(rep, indent=2))
        self.assertEqual(self.check(rep, "hook_config")["status"], "PASS")
        self.assertEqual(self.check(rep, "double_registration")["status"], "PASS")

    def test_broken_json_fails(self):
        p = self.user_home / ".claude" / "settings.json"
        p.parent.mkdir(parents=True)
        p.write_text("{ not json", encoding="utf-8")
        rc, rep, _ = self.doctor()
        self.assertEqual(rc, 1)
        self.assertIn("invalid JSON", self.check(rep, "hook_config")["detail"])

    def test_other_optimizers_are_info(self):
        self.settings({"hooks": {"PreToolUse": [OTHER_HOOK]},
                       "enabledPlugins": {"caveman@x": True}})
        rc, rep, _ = self.doctor()
        c = self.check(rep, "other_optimizers")
        self.assertEqual(c["status"], "INFO")
        self.assertEqual({h["name"] for h in c["data"]}, {"rtk", "caveman"})
        self.assertEqual(rc, 0)

    def test_host_version(self):
        rc, rep, _ = self.doctor("--host-version", "1.0.0")
        self.assertEqual(self.check(rep, "host_version")["status"], "WARN")
        rc, rep, _ = self.doctor("--host-version", hostcaps.MIN_HOST_VERSION)
        self.assertEqual(self.check(rep, "host_version")["status"], "PASS")
        rc, rep, _ = self.doctor()
        self.assertEqual(self.check(rep, "host_version")["status"], "INFO")

    def test_host_version_from_install_dir(self):
        (self.base / "home" / ".local" / "share" / "claude" / "versions" / "2.1.200").mkdir(
            parents=True)
        (self.base / "userprofile" / ".local" / "share" / "claude" / "versions"
         / "2.1.200").mkdir(parents=True)
        rc, rep, _ = self.doctor()
        c = self.check(rep, "host_version")
        self.assertEqual(c["status"], "PASS")
        self.assertEqual(c["data"]["version"], "2.1.200")

    def test_plugin_without_tokenme_python_warns(self):
        self.settings({"enabledPlugins": {"tokenme@tokenme": True}})
        rc, rep, _ = self.doctor()
        self.assertEqual(self.check(rep, "plugin_python")["status"], "WARN")
        rc, rep, _ = self.doctor(env={"TOKENME_PYTHON": sys.executable})
        self.assertEqual(self.check(rep, "plugin_python")["status"], "PASS")

    def test_plugin_shell_needs_git_bash_on_windows(self):
        from tokenme import doctor
        ctx = {"plugins": [{"id": "tokenme@tokenme", "source": "x"}], "files": [],
               "installed": {}}
        empty = {"PATH": str(self.base / "nobin")}
        c = doctor.check_plugin_shell(ctx, empty, platform="win32")
        self.assertEqual(c["status"], "FAIL")
        self.assertIn("Git Bash", c["title"])
        # POSIX hosts and a disabled plugin are fine
        self.assertEqual(doctor.check_plugin_shell(ctx, empty, platform="linux")["status"], "PASS")
        self.assertEqual(doctor.check_plugin_shell(
            {"plugins": [], "files": [], "installed": {}}, empty, platform="win32")["status"],
            "PASS")
        # a standard Git install, or CLAUDE_CODE_GIT_BASH_PATH, passes
        bash = self.base / "pf" / "Git" / "bin" / "bash.exe"
        bash.parent.mkdir(parents=True)
        bash.write_bytes(b"")
        c = doctor.check_plugin_shell(ctx, dict(empty, ProgramFiles=str(self.base / "pf")),
                                      platform="win32")
        self.assertEqual(c["status"], "PASS")
        c = doctor.check_plugin_shell(ctx, dict(empty, CLAUDE_CODE_GIT_BASH_PATH=str(bash)),
                                      platform="win32")
        self.assertEqual(c["status"], "PASS")
        # WSL's System32 launcher is not Git Bash
        wsl = self.base / "Windows" / "System32" / "bash.exe"
        wsl.parent.mkdir(parents=True)
        wsl.write_bytes(b"")
        c = doctor.check_plugin_shell(ctx, {"PATH": str(wsl.parent)}, platform="win32")
        self.assertEqual(c["status"], "FAIL")

    def test_ledger(self):
        home = self.base / "tokenme-home"
        (home / "sessions").mkdir(parents=True, exist_ok=True)
        (home / "sessions" / "s.jsonl").write_text('{"kept": 1}\n', encoding="utf-8")
        rc, rep, _ = self.doctor()
        c = self.check(rep, "ledger")
        self.assertEqual(c["status"], "PASS")
        self.assertEqual(c["data"]["files"], 1)


class TestDoctorReadOnly(DoctorCase):

    def test_doctor_writes_nothing(self):
        self.settings({"hooks": V010_HOOKS, "enabledPlugins": {"tokenme@tokenme": True}})
        run_cli(["doctor", "--project", str(self.project)], self.base)   # makes dirs
        before = _listing(self.base)
        time.sleep(0.05)
        for args in ([], ["--json"]):
            run_cli(["doctor", "--project", str(self.project)] + args, self.base)
        self.assertEqual(_listing(self.base), before)
        self.assertFalse((self.base / "tokenme-home" / "sessions").exists())

    def test_doctor_has_no_write_calls_outside_bundle(self):
        src = (ROOT / "tokenme" / "doctor.py").read_text(encoding="utf-8")
        body = src.split("def write_bundle", 1)[0]
        for bad in ("open(path, \"w\"", "os.makedirs", ".write_text", "os.remove",
                    "os.replace", "mkdir("):
            self.assertNotIn(bad, body)


class TestBundle(DoctorCase):

    def test_bundle_is_redacted(self):
        secret_email = "jane.doe@example.com"
        key = "sk-ant-" + "a1B2c3D4e5F6g7H8i9J0"
        self.settings({"hooks": V010_HOOKS, "enabledPlugins": {"tokenme@tokenme": True},
                       "env": {"NOTE": secret_email, "KEY": key}})
        bad_home = self.user_home / "OneDrive" / "tokenme"
        stub = self.base / "Microsoft" / "WindowsApps" / "python3.exe"
        stub.parent.mkdir(parents=True)
        stub.write_bytes(b"")
        proc = run_cli(["doctor", "--bundle", "--project", str(self.project)], self.base,
                       env={"TOKENME_HOME": str(bad_home), "TOKENME_PYTHON": str(stub)})
        self.assertEqual(proc.returncode, 1)
        files = list((bad_home / "support").glob("doctor-*.json"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text(encoding="utf-8")
        doc = json.loads(text)
        variants = {str(self.user_home), str(self.user_home).replace("\\", "/"),
                    str(self.user_home).replace("\\", "\\\\")}
        for v in variants:
            self.assertNotIn(v.lower(), text.lower())
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text))
        self.assertIsNone(re.search(r"sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}"
                                    r"|AKIA[0-9A-Z]{16}", text))
        self.assertNotIn("hook_record.py", text)        # no command content
        self.assertEqual(doc["tokenme_version"], doctor.__version__)
        self.assertIn("python", doc)
        ids = {c["id"]: c for c in doc["checks"]}
        self.assertEqual(ids["legacy_entries"]["status"], "FAIL")
        self.assertEqual(ids["legacy_entries"]["entries_to_remove"], 3)
        self.assertIn("never uploaded", proc.stderr.decode("utf-8")
                      .replace("nothing was uploaded", "never uploaded"))

    def test_redact_function(self):
        home = r"C:\Users\Jane Doe"
        s = (r"C:\Users\Jane Doe\x C:/Users/Jane Doe/y c:\users\jane doe\z "
             "mail jane@corp.io key ghp_" + "A" * 20 + " AKIA" + "B" * 16)
        out = doctor.redact(s, home)
        self.assertNotIn("Jane", out)
        self.assertNotIn("jane", out.lower().replace("<user>", ""))
        self.assertNotIn("@corp.io", out)
        self.assertNotIn("ghp_", out)
        self.assertNotIn("AKIA", out)


if __name__ == "__main__":
    unittest.main()
