"""TM-31: bin/ launchers keep LF where needed and prepend PYTHONPATH.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from tokenme import __version__  # noqa: E402
from _support import find_bash, regression, sandbox_env  # noqa: E402

# Written into an extra PYTHONPATH dir; records sys.path at interpreter start.
_PROBE = (
    "import os, sys\n"
    "with open(os.environ['TM31_PROBE_OUT'], 'w') as fh:\n"
    "    fh.write('\\n'.join(sys.path))\n")


class TestLauncherFiles(unittest.TestCase):

    @regression("TM-31")
    def test_tm31_gitattributes_pins_lf(self):
        text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("bin/tokenme text eol=lf", text)
        self.assertIn("*.sh text eol=lf", text)

    def test_tm31_git_resolves_lf_for_bin_tokenme(self):
        git = shutil.which("git")
        if not git or not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        r = subprocess.run([git, "check-attr", "eol", "bin/tokenme"], cwd=str(ROOT),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertIn(b"eol: lf", r.stdout)

    def test_tm31_bin_tokenme_has_no_crlf(self):
        self.assertNotIn(b"\r", (BIN / "tokenme").read_bytes())

    @regression("TM-31")
    def test_tm31_launchers_prepend_pythonpath(self):
        ps1 = (BIN / "tokenme.ps1").read_text(encoding="utf-8")
        self.assertIn("$here;$env:PYTHONPATH", ps1)
        sh = (BIN / "tokenme").read_text(encoding="utf-8")
        self.assertIn("${PYTHONPATH:+:$PYTHONPATH}", sh)
        cmd = (BIN / "tokenme.cmd").read_text(encoding="utf-8")
        self.assertIn("%HERE%;%PYTHONPATH%", cmd)


class TestLauncherRuns(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-tm31-"))
        self.extra = self.tmp / "extra"
        self.extra.mkdir()
        (self.extra / "sitecustomize.py").write_text(_PROBE, encoding="utf-8")
        self.out = self.tmp / "syspath.txt"
        self.env = sandbox_env(self.tmp / "sbx", {
            "TOKENME_PYTHON": sys.executable, "PYTHONPATH": str(self.extra),
            "TM31_PROBE_OUT": str(self.out)})

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def assert_prepended(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tokenme " + __version__, r.stdout.decode("utf-8", "replace"))
        # No probe output means the caller's PYTHONPATH was dropped entirely.
        self.assertTrue(self.out.is_file(), "PYTHONPATH entry was overwritten")
        paths = [os.path.normcase(os.path.abspath(p))
                 for p in self.out.read_text(encoding="utf-8").splitlines() if p]
        root = os.path.normcase(str(ROOT))
        extra = os.path.normcase(str(self.extra))
        self.assertIn(root, paths)
        self.assertIn(extra, paths)       # the caller's PYTHONPATH survives
        self.assertLess(paths.index(root), paths.index(extra))

    # Not @regression: it skips off Windows, and the proof job runs on ubuntu.
    def test_tm31_powershell_launcher_keeps_pythonpath(self):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if os.name != "nt" or not ps:
            self.skipTest("Windows PowerShell not available")
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                            "Bypass", "-File", str(BIN / "tokenme.ps1"), "--version"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=self.env, timeout=120)
        self.assert_prepended(r)

    def test_tm31_bash_launcher_runs_and_keeps_pythonpath(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available")
        env = dict(self.env)
        if os.name == "nt":
            env["TOKENME_PYTHON"] = sys.executable.replace("\\", "/")
        r = subprocess.run([bash, str(BIN / "tokenme").replace("\\", "/"), "--version"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=env, timeout=120)
        if os.name == "nt":
            # Git Bash joins with ':' and MSYS rewrites the list for Windows
            # Python, so on Windows only check that the launcher runs.
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("tokenme " + __version__, r.stdout.decode("utf-8", "replace"))
        else:
            self.assert_prepended(r)


if __name__ == "__main__":
    unittest.main()
