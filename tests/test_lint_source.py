"""P0-1: scripts/lint_source.py catches BOMs, mojibake, 3.8-incompatible syntax
and bare interpreter spawns (TM-09, TM-30), and the repository itself is clean.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "lint_source.py"
FIX = ROOT / "tests" / "fixtures" / "lint"
sys.path.insert(0, str(ROOT / "scripts"))

import lint_source  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from _support import regression  # noqa: E402


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, cwd=str(ROOT), timeout=120)


class TestLintFixtures(unittest.TestCase):

    def assert_flags(self, name, code):
        r = _run(FIX / name)
        out = r.stdout.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 1, out)
        self.assertIn(code, out)

    def test_bom_fixture_fails(self):
        self.assert_flags("bom.py", "L002")

    def test_mojibake_fixture_fails(self):
        self.assert_flags("mojibake.py", "L003")

    def test_bare_python3_subprocess_fails(self):
        self.assert_flags("bare_python3_subprocess.py", "L004")

    def test_py310_syntax_fails(self):
        self.assert_flags("py310_syntax.py", "L001")

    def test_clean_fixture_passes(self):
        self.assertEqual(_run(FIX / "clean.py").returncode, 0)

    def test_missing_path_is_usage_error(self):
        self.assertEqual(_run(FIX / "nope.py").returncode, 2)


class TestLintUnits(unittest.TestCase):

    def lint_text(self, text, name="t.py"):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / name
            p.write_bytes(text.encode("utf-8"))
            return [f[2] for f in lint_source.lint_file(str(p), spawn_check=True)]

    def test_spawn_variants(self):
        for src in ('import subprocess\nsubprocess.Popen(["py", "-3"])\n',
                    'import subprocess\nsubprocess.check_output(("python", "-V"))\n',
                    'import os\nos.system("python3 -m tokenme")\n',
                    'import subprocess\nsubprocess.run(args=["python3.12"])\n',
                    'import subprocess\nsubprocess.run(["python.exe"])\n'):
            self.assertEqual(self.lint_text(src), ["L004"], src)

    def test_spawn_allowed(self):
        for src in ('import subprocess, sys\nsubprocess.run([sys.executable])\n',
                    'import subprocess\nsubprocess.run(["pytest", "-q"])\n',
                    'import subprocess\nsubprocess.run(["powershell", "-c", "x"])\n',
                    'x = ["python3"]\n'):
            self.assertEqual(self.lint_text(src), [], src)

    def test_legit_non_ascii_is_not_mojibake(self):
        # Real arrows, em dashes, accents and emoji are fine; only the
        # cp1252 double encoding is flagged.
        text = 'S = "\u2192 \u2014 caf\u00e9 S\u00e3o \U0001F4DD"\n'
        self.assertEqual(self.lint_text(text), [])

    def test_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "x.md"
            p.write_bytes(b"ok\n\xff\xfe bad\n")
            codes = [f[2] for f in lint_source.lint_file(str(p))]
        self.assertEqual(codes, ["L005"])


class TestRepositoryIsClean(unittest.TestCase):

    @regression("TM-09")
    def test_tm09_repository_passes_lint(self):
        r = _run()
        self.assertEqual(r.returncode, 0, r.stdout.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
