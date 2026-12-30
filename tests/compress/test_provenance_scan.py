"""P3-2: bench/provenance/scan.py on synthetic snapshots.

The real scan needs pinned local snapshots of other products and has not
been run here (bench/provenance/README.md); this only tests the scanner.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

from ._compsupport import ROOT, sandbox_env

SCAN = ROOT / "bench" / "provenance" / "scan.py"

COPIED = '''
def _split_operators(cmd: str) -> list:
    """Split on unquoted shell control operators -> [(op_before, text)]."""
    parts: list = []
'''
UNRELATED = "fn main() { let x = vec![1, 2, 3]; for i in x { println!(\"{}\", i); } }\n"


class TestProvenanceScan(unittest.TestCase):

    def _run(self, snap, *extra):
        with tempfile.TemporaryDirectory() as base:
            out = os.path.join(base, "scan.json")
            cp = subprocess.run([sys.executable, str(SCAN), "--snapshots", snap, "--json", out]
                                + list(extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=sandbox_env(os.path.join(base, "env")), cwd=str(ROOT), timeout=300)
            report = None
            if os.path.isfile(out):
                with open(out, encoding="utf-8") as fh:
                    report = json.load(fh)
        return cp, report

    def _snap(self, root, files, pinned=True):
        os.makedirs(os.path.join(root, "other"))
        for name, text in files.items():
            with open(os.path.join(root, "other", name), "w", encoding="utf-8") as fh:
                fh.write(text)
        if pinned:
            with open(os.path.join(root, "SNAPSHOTS.json"), "w", encoding="utf-8") as fh:
                json.dump({"other": {"commit": "0" * 40, "licence": "test"}}, fh)

    def test_shared_span_is_reported_with_its_source(self):
        with tempfile.TemporaryDirectory() as snap:
            self._snap(snap, {"lib.py": "# vendored\n" + COPIED, "main.rs": UNRELATED})
            cp, report = self._run(snap, "--target", "tokenme/cmdline.py")
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertEqual(report["unallowed"], 1)
        span = report["spans"][0]
        self.assertEqual(span["file"], "tokenme/cmdline.py")
        self.assertEqual(span["source"], "other/lib.py")
        self.assertGreaterEqual(span["tokens"], 12)

    def test_unrelated_snapshot_is_clean_and_allowlist_applies(self):
        with tempfile.TemporaryDirectory() as snap:
            self._snap(snap, {"main.rs": UNRELATED})
            cp, report = self._run(snap, "--target", "tokenme/cmdline.py")
            self.assertEqual(cp.returncode, 0, cp.stdout)
            self.assertEqual(report["spans"], [])
        with tempfile.TemporaryDirectory() as snap, tempfile.TemporaryDirectory() as tmp:
            self._snap(snap, {"lib.py": COPIED})
            allow = os.path.join(tmp, "allow.txt")
            with open(allow, "w", encoding="utf-8") as fh:
                fh.write(COPIED.replace("\n", " ") + "\t# test entry\n")
            cp, report = self._run(snap, "--target", "tokenme/cmdline.py", "--allowlist", allow)
        self.assertEqual(cp.returncode, 0, cp.stdout)
        self.assertTrue(report["spans"] and all(s["allowed"] for s in report["spans"]))

    def test_unpinned_snapshot_is_refused(self):
        with tempfile.TemporaryDirectory() as snap:
            self._snap(snap, {"main.rs": UNRELATED}, pinned=False)
            cp, _ = self._run(snap)
        self.assertEqual(cp.returncode, 2)
        self.assertIn(b"no pin", cp.stderr)


if __name__ == "__main__":
    unittest.main()
