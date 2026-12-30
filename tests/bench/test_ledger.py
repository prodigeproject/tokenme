"""Hash-chained attempts ledger (P2-1): bench/ledger.py.

Each line carries the previous line's hash and its own; verify names the
first broken line; result files are write-once; one lock per result root.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

from ._benchsupport import BENCH, sandbox_env

import ledger  # noqa: E402


def _verify(target, tmp):
    return subprocess.run([sys.executable, str(BENCH / "ledger.py"), "verify", str(target)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=sandbox_env(pathlib.Path(tmp) / "env"), timeout=60)


class LedgerTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.path = self.tmp / "root" / ledger.ATTEMPTS
        led = ledger.Ledger(self.path)
        for i in range(1, 6):
            led.append({"kind": "attempt", "cell_id": "c%d" % i, "attempt": 1,
                        "cost_usd": 0.1 * i})

    def tearDown(self):
        self._tmp.cleanup()

    def _lines(self):
        return self.path.read_bytes().split(b"\n")[:-1]

    def _write(self, lines):
        self.path.write_bytes(b"\n".join(lines) + b"\n")

    def test_chain_intact(self):
        self.assertEqual(ledger.verify_file(self.path), 5)
        r = _verify(self.path.parent, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        recs = ledger.read_records(self.path)
        self.assertEqual(recs[0]["prev_sha256"], ledger.GENESIS)
        for a, b in zip(recs, recs[1:]):
            self.assertEqual(b["prev_sha256"], a["line_sha256"])

    def test_hash_chain(self):
        """Tampering with one middle line: verify exits 1 and names that line."""
        lines = self._lines()
        rec = json.loads(lines[2])
        rec["cost_usd"] = 0.0
        lines[2] = ledger.canonical(rec)
        self._write(lines)
        r = _verify(self.path.parent, self.tmp)
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"line 3", r.stdout)
        with self.assertRaises(ledger.LedgerError) as cm:
            ledger.verify_file(self.path)
        self.assertEqual(cm.exception.line, 3)

    def test_rehashed_tamper_breaks_next_line(self):
        lines = self._lines()
        rec = json.loads(lines[2])
        rec["cost_usd"] = 0.0
        rec["line_sha256"] = ledger.line_hash(rec)
        lines[2] = ledger.canonical(rec)
        self._write(lines)
        r = _verify(self.path, self.tmp)
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"line 4", r.stdout)
        self.assertIn(b"line 3", r.stdout)

    def test_deleted_line_detected(self):
        lines = self._lines()
        del lines[1]
        self._write(lines)
        with self.assertRaises(ledger.LedgerError) as cm:
            ledger.verify_file(self.path)
        self.assertEqual(cm.exception.line, 2)

    def test_torn_final_line_detected(self):
        self.path.write_bytes(self.path.read_bytes() + b'{"seq": 6')
        self.assertEqual(_verify(self.path, self.tmp).returncode, 1)

    def test_append_continues_chain_in_new_process_object(self):
        led = ledger.Ledger(self.path)
        rec = led.append({"kind": "attempt", "cell_id": "c6"})
        self.assertEqual(rec["seq"], 6)
        self.assertEqual(ledger.verify_file(self.path), 6)

    def test_write_once(self):
        target = self.tmp / "root" / "cells" / "x" / "result.json"
        ledger.write_once(target, "first")
        with self.assertRaises(FileExistsError):
            ledger.write_once(target, "second")
        self.assertEqual(target.read_text(encoding="utf-8"), "first")

    def test_lock_is_exclusive(self):
        root = self.tmp / "root"
        with ledger.RootLock(root):
            code = ("import sys; sys.path.insert(0, %r); import ledger\n"
                    "try:\n ledger.RootLock(%r).acquire()\nexcept ledger.LockHeld:\n"
                    " sys.exit(3)\nsys.exit(0)\n" % (str(BENCH), str(root)))
            r = subprocess.run([sys.executable, "-c", code], timeout=60,
                               env=sandbox_env(self.tmp / "env"))
            self.assertEqual(r.returncode, 3)
        r = subprocess.run([sys.executable, "-c", code], timeout=60,
                           env=sandbox_env(self.tmp / "env"))
        self.assertEqual(r.returncode, 0)

    def test_usage_errors(self):
        r = _verify(self.tmp / "nope", self.tmp)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
