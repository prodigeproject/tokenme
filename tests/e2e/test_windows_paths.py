"""P1-2: hook commands under hostile Windows paths.

TOKENME_HOME and the plugin root (a copy of tokenme/ and hooks/) sit under
'<tmp>/Test User/Ünïcødé dir/' and under a path longer than 260 chars. Each
generated command runs through every shell available here (Windows
PowerShell 5.1, pwsh 7, Git Bash; bash elsewhere), must exit 0 with no
stdout, and must record exactly 1 event. Commands come from
`print-hooks --hooks-dir <copy>/tokenme/hooks` and from the plugin
hooks/hooks.json with CLAUDE_PLUGIN_ROOT set. Shells that are missing are
skipped. The windows-latest CI leg runs all three.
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
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from tokenme import cli  # noqa: E402
from _support import find_bash, sandbox_env  # noqa: E402

UNICODE_DIR = os.path.join("Test User", "Ünïcødé dir")


def _shells():
    out = {}
    bash = find_bash()
    if bash:
        out["bash"] = [bash, "-c"]
    if os.name == "nt":
        for name in ("powershell", "pwsh"):
            exe = shutil.which(name)
            if exe:
                out[name] = [exe, "-NoProfile", "-NonInteractive", "-Command"]
    return out


SHELLS = _shells()


def _long_dir(base):
    """A directory whose absolute path is longer than 260 characters."""
    p = pathlib.Path(base)
    i = 0
    while len(str(p)) <= 270:
        p = p / ("segment-%02d-%s" % (i, "x" * 30))
        i += 1
    return p


class _PathCase(unittest.TestCase):

    def make_root(self, where):
        """Plugin root copy (tokenme/, hooks/) plus TOKENME_HOME under *where*."""
        try:
            where.mkdir(parents=True, exist_ok=True)
            root = where / "plugin root"
            shutil.copytree(str(ROOT / "tokenme"), str(root / "tokenme"),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            shutil.copytree(str(ROOT / "hooks"), str(root / "hooks"),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            home = where / "tokenme home"
            home.mkdir()
        except OSError as exc:
            self.skipTest("cannot create %s: %s" % (where, exc))
        return root, home

    def commands(self, root):
        """[(label, runner names, command, extra env)] for this root."""
        out = []
        hooks_dir = str(root / "tokenme" / "hooks")
        py = cli.check_interpreter(sys.executable)
        for shell in ("bash", "powershell"):
            cfg = cli.hook_config("claude-code", shell, py, hooks_dir)
            cmd = cfg["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
            runners = ["bash"] if shell == "bash" else ["powershell", "pwsh"]
            out.append(("print-hooks/%s" % shell, runners, cmd, {}))
        plugin = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        cmd = plugin["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        out.append(("plugin hooks.json", ["bash"], cmd,
                    {"CLAUDE_PLUGIN_ROOT": str(root).replace("\\", "/"),
                     "TOKENME_PYTHON": sys.executable}))
        return out

    def run_matrix(self, where):
        if not SHELLS:
            self.skipTest("no shell available")
        root, home = self.make_root(where)
        ran = 0
        for label, runners, cmd, extra in self.commands(root):
            for runner in runners:
                if runner not in SHELLS:
                    continue
                sid = "wp-%d" % ran
                with self.subTest(command=label, shell=runner):
                    env = sandbox_env(where / "sandbox", dict(extra, TOKENME_HOME=str(home)))
                    env.pop("PYTHONPATH", None)          # the root copy must suffice
                    payload = json.dumps({"session_id": sid, "tool_name": "Bash",
                                          "tool_response": "out é"}).encode("utf-8")
                    r = subprocess.run(SHELLS[runner] + [cmd], input=payload, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       timeout=60)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(r.stdout, b"")
                    f = home / "sessions" / (sid + ".jsonl")
                    self.assertTrue(f.is_file(), (label, runner, r.stderr))
                    self.assertEqual(len(f.read_text(encoding="utf-8").splitlines()), 1)
                ran += 1
        if not ran:
            self.skipTest("no shell matched a command")


class TestWindowsPaths(_PathCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-paths-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)

    def test_spaces_and_non_ascii(self):
        self.run_matrix(self.base / UNICODE_DIR)

    def test_long_path_over_260(self):
        where = _long_dir(self.base / UNICODE_DIR)
        self.assertGreater(len(str(where)), 260)
        self.run_matrix(where)


if __name__ == "__main__":
    unittest.main()
