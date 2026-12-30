"""P0-1: scripts/hostcheck.py flags a temp-dir default interpreter and dead
registry entries, and never needs the real host to be clean to be tested.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hostcheck.py"
FIX = ROOT / "tests" / "fixtures" / "hostcheck"
sys.path.insert(0, str(ROOT / "scripts"))

import hostcheck  # noqa: E402


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT)] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=60)


class TestHostcheckFixtures(unittest.TestCase):

    def test_temp_default_fails_and_names_entry(self):
        r = _run("--assert-clean", "--from-fixture",
                 str(FIX / "py_list_temp_default.txt"))
        self.assertEqual(r.returncode, 1, r.stderr)
        err = r.stderr.decode("utf-8", "replace")
        self.assertIn("-V:3.15", err)
        self.assertIn("pythoncore-3.15-64", err)
        snap = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual(len(snap["problems"]), 1)

    def test_clean_fixture_passes(self):
        # A non-default entry under temp is not a problem; only the default is.
        r = _run("--assert-clean", "--from-fixture", str(FIX / "py_list_clean.txt"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.decode("utf-8"))["problems"], [])

    def test_registry_entry_without_executable_fails(self):
        r = _run("--assert-clean", "--from-fixture", str(FIX / "registry_missing.json"))
        self.assertEqual(r.returncode, 1)
        err = r.stderr.decode("utf-8", "replace")
        self.assertIn("PythonCore 3.14", err)
        self.assertNotIn("3.13 (", err)
        self.assertNotIn("Astral", err)   # only PythonCore entries are checked

    def test_registry_clean_fixture_passes(self):
        r = _run("--assert-clean", "--from-fixture", str(FIX / "registry_clean.json"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_without_assert_clean_reports_but_exits_zero(self):
        r = _run("--from-fixture", str(FIX / "py_list_temp_default.txt"))
        self.assertEqual(r.returncode, 0)
        self.assertTrue(json.loads(r.stdout.decode("utf-8"))["problems"])

    def test_missing_fixture_is_usage_error(self):
        r = _run("--from-fixture", str(FIX / "does-not-exist.txt"))
        self.assertEqual(r.returncode, 2)


class TestHostcheckUnits(unittest.TestCase):

    def test_parse_py_list_without_paths(self):
        rows = hostcheck.parse_py_list(" -V:3.15 *        Python 3.15.0\n"
                                       " -V:3.13          Python 3.13 (64-bit)\n")
        self.assertEqual([r["tag"] for r in rows], ["3.15", "3.13"])
        self.assertTrue(rows[0]["default"])
        self.assertIsNone(rows[0]["path"])

    def test_scratchpad_marker_flags_outside_temp(self):
        snap = {"py_list": {"stdout": " -V:3.15 * D:\\work\\scratchpad\\py\\python.exe"},
                "temp_roots": [tempfile.gettempdir()]}
        self.assertEqual(len(hostcheck.problems(snap)), 1)

    def test_live_snapshot_is_read_only_and_serialisable(self):
        # Probes the real host but asserts nothing about its cleanliness.
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "snap.json"
            r = _run("--out", str(out))
            self.assertTrue(out.is_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        snap = json.loads(r.stdout.decode("utf-8"))
        for key in ("path", "which", "registry", "temp_roots", "problems"):
            self.assertIn(key, snap)


if __name__ == "__main__":
    unittest.main()
