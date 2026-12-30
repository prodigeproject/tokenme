"""Redundant post-compaction re-reads (P3-7 exploratory metric): bench/continuity/rereads.py.

Offline only, on synthetic transcripts with known reads, edits and
compaction boundaries.
"""
from __future__ import annotations

import json
import sys
import unittest

from ._benchsupport import BENCH, ROOT

if str(BENCH / "continuity") not in sys.path:
    sys.path.insert(0, str(BENCH / "continuity"))
import rereads  # noqa: E402


def _call(name, inp, cwd="/w"):
    return json.dumps({"type": "assistant", "cwd": cwd, "message": {"role": "assistant",
                       "content": [{"type": "tool_use", "id": "x", "name": name,
                                    "input": inp}]}})


BOUNDARY = json.dumps({"type": "system", "subtype": "compact_boundary"})


class TestRereads(unittest.TestCase):

    def test_counts_only_unchanged_files_read_before_the_boundary(self):
        lines = [
            _call("Read", {"file_path": "/w/a.py"}),
            _call("Read", {"file_path": "/w/b.py"}),
            _call("Bash", {"command": "cat c.txt"}),
            _call("Read", {"file_path": "/w/d.py"}),
            _call("Edit", {"file_path": "/w/b.py", "old_string": "x", "new_string": "y"}),
            BOUNDARY,
            _call("Read", {"file_path": "/w/a.py"}),          # redundant
            _call("Read", {"file_path": "/w/a.py"}),          # counted once
            _call("Read", {"file_path": "/w/b.py"}),          # edited since: not redundant
            _call("Bash", {"command": "Get-Content -Raw /w/c.txt"}),   # redundant
            _call("Read", {"file_path": "/w/new.py"}),        # never read before
            _call("Edit", {"file_path": "/w/d.py", "old_string": "x", "new_string": "y"}),
            _call("Read", {"file_path": "/w/d.py"}),          # edited after the boundary
            _call("Bash", {"command": "cat a.py | head"}),    # a pipe: not a plain read
        ]
        res = rereads.rereads(lines)
        self.assertEqual(res["compactions"], 1)
        self.assertEqual(res["redundant"], 2)
        self.assertEqual(res["files"], ["/w/a.py", "/w/c.txt"])
        self.assertEqual(res["reads_after"], 6)

    def test_no_boundary_no_rereads_and_sidechain_ignored(self):
        side = json.loads(_call("Read", {"file_path": "/w/a.py"}))
        side["isSidechain"] = True
        lines = [_call("Read", {"file_path": "/w/a.py"}), _call("Read", {"file_path": "/w/a.py"})]
        self.assertEqual(rereads.rereads(lines)["redundant"], 0)
        lines = [json.dumps(side), BOUNDARY, _call("Read", {"file_path": "/w/a.py"})]
        self.assertEqual(rereads.rereads(lines)["redundant"], 0)

    def test_long_fixture_with_a_boundary(self):
        path = ROOT / "tests" / "fixtures" / "transcripts" / "long_4.jsonl"
        with open(path, encoding="utf-8") as f:
            res = rereads.rereads(f)
        self.assertEqual(res["compactions"], 1)
        self.assertGreaterEqual(res["reads_after"], res["redundant"])

    def test_bash_read_target(self):
        self.assertEqual(rereads.bash_read_target("cat -n src/x.py"), "src/x.py")
        self.assertIsNone(rereads.bash_read_target("cat a b"))
        self.assertIsNone(rereads.bash_read_target("cat $(ls)"))
        self.assertIsNone(rereads.bash_read_target("ls x"))


if __name__ == "__main__":
    unittest.main()
