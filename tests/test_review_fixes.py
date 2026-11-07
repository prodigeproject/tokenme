"""Regressions for review findings on the P0-2..P0-5 work.

TM-14 (compaction must not double-count a spill that is open elsewhere, and
order is the same before and after), TM-15 (well-formed JSON with wrong field
types is a corrupt line), TM-24 (closed stdout pipe, --debug one-liner,
selfcheck exit code), TM-02 (PowerShell typographic apostrophes), TM-11
(notice wording for reserved device names).
Run: python -m unittest discover -s tests
"""
import base64
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenme import cli, tracker  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from _support import regression  # noqa: E402

_ENV_KEYS = ("TOKENME_HOME", "TOKENME_SESSION", "TOKENME_DEBUG",
             "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "TERM_SESSION_ID")


class _Case(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in _ENV_KEYS}
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-rev-"))
        self.home = self.root / "home"
        os.environ["TOKENME_HOME"] = str(self.home)
        self.sdir = tracker.sessions_dir()
        self.sdir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(str(self.root), ignore_errors=True)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def write(self, name, *events):
        (self.sdir / name).write_bytes(
            b"".join(tracker._encode_line(e) for e in events))

    def env(self):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        return env


def _ev(ts, kept, raw=None):
    e = {"ts": ts, "kind": "x", "kept": kept, "raw": raw,
         "measurement_status": "measured" if raw is not None else "unknown_raw"}
    return e


class TestCompactTM14(_Case):
    def test_tm14_compact_skips_spill_open_elsewhere_no_double_count(self):
        """TM-14: a spill held open (a concurrent report) is
        skipped, never appended while it stays on disk."""
        self.write("s1.jsonl", _ev(1, 5))
        self.write("s1.spill-1-1.jsonl", _ev(2, 7))
        self.write("s1.spill-1-2.jsonl", _ev(3, 1))
        self.assertEqual(len(tracker.load_session("s1")), 3)
        held = self.sdir / "s1.spill-1-2.jsonl"
        real_replace = os.replace

        def replace(src, dst):
            # Windows refuses to rename a file another process has open;
            # emulate that everywhere so the test runs on every OS
            if os.path.basename(str(src)) == held.name:
                raise PermissionError(32, "being used by another process", str(src))
            return real_replace(src, dst)

        with mock.patch.object(tracker.os, "replace", side_effect=replace):
            res = tracker.compact_spills("s1")
        self.assertEqual(res, [{"session": "s1", "spill_files": 2, "events": 1,
                                "compacted": False, "skipped_files": 1}])
        self.assertEqual([e["kept"] for e in tracker.load_session("s1")], [5, 7, 1])
        self.assertTrue(held.exists())
        # next run folds the one that was in use
        self.assertTrue(tracker.compact_spills("s1")[0]["compacted"])
        self.assertEqual([e["kept"] for e in tracker.load_session("s1")], [5, 7, 1])
        self.assertEqual(tracker.spill_files("s1"), [])

    @unittest.skipUnless(os.name == "nt", "Windows share-mode semantics")
    def test_tm14_compact_real_open_handle_windows(self):
        """TM-14: real open() handle, real WinError 32."""
        self.write("w.jsonl", _ev(1, 5))
        self.write("w.spill-1-1.jsonl", _ev(2, 7))
        self.write("w.spill-1-2.jsonl", _ev(3, 1))
        with open(str(self.sdir / "w.spill-1-2.jsonl"), "rb"):
            res = tracker.compact_spills("w")
            self.assertEqual(res[0]["skipped_files"], 1)
            self.assertEqual(len(tracker.load_session("w")), 3)
        rc, _, err = self.main("sessions", "--compact")
        self.assertEqual(rc, 0, err)
        self.assertEqual([e["kept"] for e in tracker.load_session("w")], [5, 7, 1])

    def test_tm14_claimed_leftover_is_folded_once(self):
        """An interrupted compaction (claimed, not yet appended) is recovered."""
        self.write("c.jsonl", _ev(1, 5))
        self.write("c.spill-1-1.jsonl" + tracker._CLAIMED, _ev(2, 7))
        self.assertEqual(tracker.list_sessions(), ["c"])
        res = tracker.compact_spills("c")
        self.assertEqual(res[0]["events"], 1)
        self.assertEqual([e["kept"] for e in tracker.load_session("c")], [5, 7])
        self.assertEqual(tracker.compact_spills("c"), [])

    def test_tm14_order_same_before_and_after_compact(self):
        self.write("o.jsonl", _ev(1, 1), _ev(3, 3))
        self.write("o.spill-1-1.jsonl", _ev(2, 2))
        before = [e["ts"] for e in tracker.load_session("o")]
        tracker.compact_spills("o")
        after = [e["ts"] for e in tracker.load_session("o")]
        self.assertEqual(before, [1, 2, 3])
        self.assertEqual(after, before)


class TestWrongTypesTM15(_Case):
    BAD = [
        {"ts": 1, "raw": "abc", "kept": 1, "measurement_status": "measured"},
        {"ts": 1, "raw": 3, "kept": [1], "measurement_status": "measured"},
        {"ts": 1, "raw": 3, "kept": "5", "measurement_status": "measured"},
        {"ts": 1, "raw": None, "kept": True},
        {"ts": 1, "kept": 1, "layer": [2]},
        {"ts": 1, "kept": 1, "method": {"a": 1}},
        {"ts": 1, "kept": 1, "metadata": [1]},
        {"ts": 1, "raw": None, "kept": 5, "metric": "provider_total_tokens",
         "metadata": {"input_tokens": "x"}},
    ]

    def test_tm15_wrong_field_types_count_as_corrupt(self):
        """TM-15: valid JSON, wrong types: skipped, not fatal."""
        for i, bad in enumerate(self.BAD):
            self.write(f"b{i}.jsonl", _ev(0, 2, 4), bad)
        for i in range(len(self.BAD)):
            ev = tracker.load_session(f"b{i}")
            self.assertEqual((len(ev), ev.corrupt_lines), (1, 1), self.BAD[i])
            tracker.aggregate(ev)
        for argv in (("sessions",), ("report",), ("report", "--json"),
                     ("report", "--session", "b1")):
            rc, _, err = self.main(*argv)
            self.assertEqual(rc, 0, (argv, err))
            self.assertNotIn("internal error", err)

    def test_tm15_good_types_still_accepted(self):
        good = [_ev(1, 2, 4), {"ts": 2.5, "kept": 3.0, "raw": 4.0},
                {"ts": 3, "raw": None, "kept": 5, "metric": "provider_total_tokens",
                 "metadata": {"input_tokens": "7", "turns": 1, "ledger": {}}}]
        self.write("g.jsonl", *good)
        ev = tracker.load_session("g")
        self.assertEqual((len(ev), ev.corrupt_lines), (3, 0))
        self.assertEqual(tracker.aggregate(ev)["provider_usage"]["input_tokens"], 7)


class TestExitContractTM24(_Case):
    def test_tm24_closed_stdout_pipe_exits_zero_quietly(self):
        """TM-24: `tokenme sessions | head -1` is not an error."""
        for i in range(400):
            self.write(f"s{i:03d}.jsonl", _ev(1, 5))
        for sub in ("sessions", "report"):
            proc = subprocess.Popen(
                [sys.executable, "-m", "tokenme", sub], cwd=str(ROOT),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
            proc.stdout.readline()
            proc.stdout.close()          # the reader goes away, like head -1
            err = proc.stderr.read().decode("utf-8", "replace")
            proc.stderr.close()
            rc = proc.wait(timeout=60)
            self.assertEqual(rc, 0, (sub, err))
            self.assertNotIn("error", err.lower(), sub)

    def test_tm24_unrelated_oserror_still_exit2(self):
        with mock.patch.object(cli, "cmd_sessions",
                               side_effect=OSError(22, "Invalid argument")):
            rc, _, err = self.main("sessions")
        self.assertEqual(rc, 2)
        self.assertIn("tokenme: error:", err)

    @regression("TM-24")
    def test_tm24_debug_keeps_one_line_error(self):
        with mock.patch.object(cli, "cmd_sessions",
                               side_effect=RuntimeError("boom")):
            rc, _, err = self.main("--debug", "sessions")
        self.assertEqual(rc, 3)
        self.assertIn("Traceback", err)
        self.assertEqual(err.strip().splitlines()[-1],
                         "tokenme: error: internal error: RuntimeError: boom")

    @regression("TM-24")
    def test_tm24_selfcheck_failure_is_internal_not_risk(self):
        with mock.patch("tokenme.selfcheck.run", return_value=1):
            rc, _, _ = self.main("selfcheck")
        self.assertEqual(rc, 3)


class TestSessionNoticeTM11(_Case):
    def test_tm11_reserved_name_notice_wording(self):
        rc, _, err = self.main("record", "--kind", "x", "--kept-tokens", "5",
                               "--session", "CON", "--quiet")
        self.assertEqual(rc, 0, err)
        self.assertIn("reserved Windows device name", err)
        self.assertNotIn("is not [A-Za-z0-9_-]", err)
        rc, _, err = self.main("record", "--kind", "x", "--kept-tokens", "5",
                               "--session", "a/b", "--quiet")
        self.assertIn("is not [A-Za-z0-9_-]{1,64}", err)


_QUOTES = ("'", "‘", "’", "‚", "‛")


class TestPsQuoteTM02(_Case):
    def test_tm02_ps_quote_doubles_every_single_quote(self):
        for q in _QUOTES:
            self.assertEqual(cli._ps_quote(f"O{q}Brien"), f"'O{q}{q}Brien'")

    @unittest.skipUnless(shutil.which("powershell") or shutil.which("pwsh"),
                         "PowerShell not available")
    def test_tm02_typographic_apostrophe_path_runs(self):
        """TM-02: a hook path with U+2019 still runs, exit 0."""
        ps = shutil.which("powershell") or shutil.which("pwsh")
        d = self.root / "O’Brien ‘hooks‛"
        d.mkdir()
        marker = d / "ran.txt"
        script = d / "hook_record.py"
        script.write_text("import pathlib, sys\n"
                          f"pathlib.Path({str(marker)!r}).write_text('ok')\n"
                          "sys.exit(1)\n", encoding="utf-8")
        cmd = cli.hook_command("claude-code", "powershell", sys.executable,
                               str(script))
        enc = base64.b64encode(cmd.encode("utf-16-le")).decode("ascii")
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive",
                            "-EncodedCommand", enc],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
