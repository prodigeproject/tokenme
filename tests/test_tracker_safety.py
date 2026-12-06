"""P0-3: tracker session-id containment, honest measurement states,
tolerant decoding and explicit purge.

Regression ids: TM-11 (session path traversal), TM-12 (raw without kept),
TM-13 ('given'/provider labelled ~est), TM-15 (one bad byte kills report).
Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenme import cli, estimate, tracker  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
import _compat  # noqa: E402
from _support import regression  # noqa: E402

_ENV_KEYS = ("TOKENME_HOME", "TOKENME_SESSION", "CLAUDE_CODE_SESSION_ID",
             "CLAUDE_SESSION_ID", "TERM_SESSION_ID")
_HASHED = re.compile(r"h-[0-9a-f]{16}")


class _TrackerCase(unittest.TestCase):
    """Fresh TOKENME_HOME under a private tmp root; session env vars cleared."""

    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in _ENV_KEYS}
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p03-"))
        self.home = self.root / "home"
        os.environ["TOKENME_HOME"] = str(self.home)
        self.sdir = tracker.sessions_dir()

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
            except SystemExit as exc:   # argparse errors exit from parse_args
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def jsonl_outside_sessions(self):
        return [p for p in self.root.rglob("*.jsonl")
                if p.resolve().parent != self.sdir.resolve()]


class TestSafeSessionId(_TrackerCase):
    def test_tm11_allowlist_kept_unchanged(self):
        for sid in ("unittest", "day-20260619", "a_b-C9", "x" * 64):
            self.assertEqual(tracker.safe_session_id(sid), sid)

    @regression("TM-11")
    def test_tm11_unsafe_values_hashed(self):
        for sid in ("../../escaped", "/abs/path", "C:\\abs\\x", "a.b", "..",
                    "x" * 65, "sp ace", "caf\u00e9", "con", "LPT1", "a\x00b"):
            got = _compat.safe_session_id(sid)   # v0.1.0: inline strip
            self.assertRegex(got, _HASHED, sid)
            # idempotent: an already-safe id maps to itself
            self.assertEqual(tracker.safe_session_id(got), got)
        self.assertNotEqual(tracker.safe_session_id("a.b"),
                            tracker.safe_session_id("a.c"))

    def test_tm11_empty_is_day_bucket(self):
        self.assertTrue(tracker.is_day_bucket(tracker.safe_session_id("")))
        self.assertTrue(tracker.is_day_bucket(tracker.safe_session_id(None)))

    @regression("TM-11")
    def test_tm11_env_and_payload_sanitized(self):
        os.environ["TOKENME_SESSION"] = "../.."
        sid = tracker.current_session_id()
        self.assertRegex(sid, _HASHED)
        os.environ.pop("TOKENME_SESSION")
        os.environ["CLAUDE_CODE_SESSION_ID"] = "cc/1"
        self.assertRegex(tracker.current_session_id(), _HASHED)
        # payload session_id outranks host env vars, TOKENME_SESSION outranks both
        self.assertEqual(tracker.current_session_id({"session_id": "pay-1"}), "pay-1")
        os.environ["TOKENME_SESSION"] = "mine"
        self.assertEqual(tracker.current_session_id({"session_id": "pay-1"}), "mine")
        os.environ.pop("TOKENME_SESSION")
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        self.assertRegex(tracker.current_session_id({"session_id": "../p"}), _HASHED)
        self.assertTrue(tracker.is_day_bucket(tracker.current_session_id()))

    @regression("TM-11")
    def test_tm11_env_dotdot_events_not_lost(self):
        """TOKENME_SESSION='../..' used to write '.jsonl' whose events vanished."""
        os.environ["TOKENME_SESSION"] = "../.."
        tracker.record(kind="x", raw_tokens=10, kept_tokens=5)
        names = tracker.list_sessions()
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], _HASHED)
        self.assertEqual(len(tracker.load_session(names[0])), 1)

    @regression("TM-11")
    def test_tm11_legacy_dot_jsonl_listed(self):
        """A legacy '.jsonl' file (empty id) is listed and its events load."""
        (self.sdir / ".jsonl").write_text(
            json.dumps({"kind": "x", "kept": 3}) + "\n", encoding="utf-8")
        self.assertIn("", tracker.list_sessions())
        self.assertEqual(len(tracker.load_session("")), 1)

    @regression("TM-11")
    def test_tm11_session_path_rejects_escape(self):
        for bad in ("../x", "..\\x", "a/b", str(self.root / "abs")):
            with self.assertRaises(ValueError):
                tracker._session_path(bad)
        # nothing was created by the refused calls
        self.assertEqual(self.jsonl_outside_sessions(), [])

    @regression("TM-11")
    def test_tm11_library_record_contained(self):
        ev = tracker.record(kind="x", kept_tokens=1, session="../../lib")
        self.assertEqual(ev["kept"], 1)
        self.assertEqual(self.jsonl_outside_sessions(), [])
        self.assertEqual(len(tracker.load_session("../../lib")), 1)


class TestSessionCli(_TrackerCase):
    @regression("TM-11")
    def test_tm11_cli_relative_and_absolute_contained(self):
        """TM-11: --session ../../escaped and an absolute path."""
        cwd = os.getcwd()
        work = self.root / "a" / "b"
        work.mkdir(parents=True)
        os.chdir(str(work))
        try:
            for value in ("../../escaped", str(self.root / "abs_written")):
                rc, out, err = self.main("record", "--kept-tokens", "5",
                                         "--session", value, "--quiet")
                self.assertEqual(rc, 0, err)
                lines = [l for l in err.splitlines() if l.strip()]
                self.assertEqual(len(lines), 1, err)
                self.assertIn("tokenme: notice:", lines[0])
                sid = tracker.safe_session_id(value)
                self.assertRegex(sid, _HASHED)
                self.assertIn(sid, lines[0])
                self.assertTrue((self.sdir / (sid + ".jsonl")).is_file())
        finally:
            os.chdir(cwd)
        self.assertEqual(self.jsonl_outside_sessions(), [])
        self.assertEqual(len(list(self.sdir.glob("h-*.jsonl"))), 2)
        # report --session with the original value finds the hashed file
        rc, out, _ = self.main("report", "--session", "../../escaped", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total"]["events"], 1)

    def test_tm11_compare_prints_safe_id(self):
        d = self.root / "in"
        d.mkdir()
        (d / "r.txt").write_text("one two three four five six", encoding="utf-8")
        (d / "k.txt").write_text("one", encoding="utf-8")
        rc, out, err = self.main("compare", "--raw", str(d / "r.txt"),
                                 "--kept", str(d / "k.txt"),
                                 "--session", "../up")
        self.assertEqual(rc, 0, err)
        sid = tracker.safe_session_id("../up")
        self.assertIn(f"recorded -> session {sid}", out)
        self.assertEqual(self.jsonl_outside_sessions(), [])

    def test_tm11_report_reads_legacy_name(self):
        """Legacy session files with unusual names are still readable."""
        legacy = self.sdir / "my.session.jsonl"
        legacy.write_text(json.dumps({"kind": "x", "raw": 10, "kept": 4,
                                      "method": "given"}) + "\n", encoding="utf-8")
        self.assertIn("my.session", tracker.list_sessions())
        rc, out, _ = self.main("report", "--session", "my.session", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total"]["saved_tokens"], 6)

    @regression("TM-11")
    def test_tm11_traversal_report_does_not_read_outside(self):
        outside = self.root / "secret.jsonl"
        outside.write_text(json.dumps({"kind": "x", "kept": 99}) + "\n",
                           encoding="utf-8")
        rc, out, _ = self.main("report", "--session", "../../secret", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total"]["events"], 0)


class TestUnknownKept(_TrackerCase):
    @regression("TM-12")
    def test_tm12_library_raw_without_kept(self):
        """TM-12: record(raw_text='x') is unknown_kept, no saving."""
        ev = tracker.record(kind="x", raw_text="x", session="tm12")
        self.assertEqual(ev["measurement_status"], "unknown_kept")
        self.assertIsNone(ev["kept"])
        self.assertIsNone(ev["saved"])
        agg = tracker.aggregate(tracker.load_session("tm12"))
        self.assertIsNone(agg["saved_tokens"])
        self.assertEqual(agg["measured_events"], 0)
        self.assertEqual(agg["unknown_kept_events"], 1)
        self.assertEqual(agg["coverage_pct"], 0.0)

    @regression("TM-12")
    def test_tm12_unknown_kept_excluded_from_savings(self):
        measured = tracker.record(kind="x", raw_tokens=100, kept_tokens=40, layer=3)
        raw_only = tracker.record(kind="x", raw_tokens=500, layer=3)
        agg = tracker.aggregate([measured, raw_only])
        self.assertEqual(agg["saved_tokens"], 60)
        self.assertEqual(agg["raw_tokens_where_known"], 100)
        self.assertEqual(agg["saved_pct_where_known"], 60.0)
        m = agg["by_metric"]["command_output_reduction"]
        self.assertEqual((m["net_saved"], m["raw"], m["measured_events"]), (60, 100, 1))
        self.assertEqual(agg["by_layer"][3]["saved"], 60)

    @regression("TM-12")
    def test_tm12_cli_raw_without_kept_exits_2(self):
        """TM-12: `tokenme record --raw f.txt` without kept exits 2."""
        f = self.root / "f.txt"
        f.write_text("some raw text here", encoding="utf-8")
        for argv in (["record", "--raw", str(f)], ["record", "--raw-tokens", "9"]):
            rc, out, err = self.main(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("tokenme: error:", err)
            self.assertIn("--kept", err)
        self.assertEqual(tracker.list_sessions(), [])
        rc, _, err = self.main("record", "--raw", str(f), "--kept-tokens", "1",
                               "--session", "ok", "--quiet")
        self.assertEqual(rc, 0, err)

    def test_tm12_compare_requires_kept(self):
        f = self.root / "f.txt"
        f.write_text("x", encoding="utf-8")
        rc, _, err = self.main("compare", "--raw", str(f))
        self.assertEqual(rc, 2)


class TestMethodLabels(_TrackerCase):
    @regression("TM-13")
    def test_tm13_given_is_not_estimate(self):
        """TM-13: aggregate of 'given' events reports 'given'."""
        self.assertEqual(
            tracker.aggregate([{"raw": 10, "kept": 5, "method": "given"}])["method"],
            "given")

    @regression("TM-13")
    def test_tm13_is_estimate_labels(self):
        self.assertFalse(estimate.is_estimate("given"))
        self.assertFalse(estimate.is_estimate("provider"))
        self.assertFalse(estimate.is_estimate("provider:codex-jsonl"))
        self.assertFalse(estimate.is_estimate("tiktoken:cl100k_base"))
        self.assertTrue(estimate.is_estimate("~est"))
        self.assertTrue(estimate.is_estimate(None))
        self.assertTrue(estimate.is_estimate("providers"))

    @regression("TM-13")
    def test_tm13_mixed_and_est(self):
        given = {"raw": 10, "kept": 5, "method": "given"}
        prov = {"kept": 7, "method": "provider:codex-jsonl"}
        est = {"raw": 10, "kept": 5, "method": "~est"}
        self.assertEqual(tracker.aggregate([given, prov])["method"], "mixed")
        self.assertEqual(tracker.aggregate([given, est])["method"], "~est")
        self.assertEqual(tracker.aggregate([prov])["method"], "provider:codex-jsonl")

    @regression("TM-13")
    def test_tm13_report_does_not_say_est_for_given(self):
        tracker.record(kind="x", raw_tokens=100, kept_tokens=50, session="g")
        rc, out, _ = self.main("report")
        self.assertEqual(rc, 0)
        self.assertNotIn("~est", out)
        self.assertIn("given", out)


class TestCorruptLines(_TrackerCase):
    def _bad_session(self):
        tracker.record(kind="x", raw_tokens=10, kept_tokens=4, session="bad")
        tracker.record(kind="x", raw_tokens=20, kept_tokens=10, session="bad")
        with (self.sdir / "bad.jsonl").open("ab") as f:
            f.write(b"\xff\xfe\n")
        tracker.record(kind="x", raw_tokens=8, kept_tokens=2, session="good")

    def test_tm15_load_counts_corrupt(self):
        self._bad_session()
        ev = tracker.load_session("bad")
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev.corrupt_lines, 1)
        self.assertEqual(tracker.aggregate(ev)["corrupt_lines"], 1)
        self.assertEqual(tracker.aggregate(list(ev))["corrupt_lines"], 0)
        self.assertEqual(tracker.aggregate(ev, corrupt_lines=5)["corrupt_lines"], 5)

    def test_tm15_torn_utf8_and_non_object_lines(self):
        tracker.record(kind="x", kept_tokens=1, session="torn")
        with (self.sdir / "torn.jsonl").open("ab") as f:
            f.write(b'{"kind":"x","label":"\xe2\x80"}\n[1,2]\n{CORRUPT}\n')
        ev = tracker.load_session("torn")
        self.assertEqual((len(ev), ev.corrupt_lines), (1, 3))

    def test_tm15_report_and_sessions_survive(self):
        """TM-15: FF FE line: report exits 0, 2 events, corrupt_lines=1."""
        self._bad_session()
        rc, out, err = self.main("report", "--json")
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["sessions"]["bad"]["events"], 2)
        self.assertEqual(data["sessions"]["bad"]["corrupt_lines"], 1)
        self.assertEqual(data["sessions"]["good"]["events"], 1)
        self.assertEqual(data["total"]["events"], 3)
        self.assertEqual(data["total"]["corrupt_lines"], 1)
        self.assertIn("corrupt", err)

        rc, out, _ = self.main("report")
        self.assertEqual(rc, 0)
        self.assertIn("corrupt_lines : 1", out)
        self.assertIn("session: good", out)

        rc, out, _ = self.main("sessions")
        self.assertEqual(rc, 0)
        listed = [l.split()[0] for l in out.splitlines() if l.strip()]
        self.assertEqual(sorted(listed), ["bad", "good"])
        self.assertIn("1 corrupt", out)


class TestPurge(_TrackerCase):
    def _aged(self, name, days):
        p = self.sdir / (name + ".jsonl")
        p.write_text(json.dumps({"kind": "x", "kept": 1}) + "\n", encoding="utf-8")
        t = time.time() - days * 86400
        os.utime(str(p), (t, t))
        return p

    def test_purge(self):
        """40-day and 5-day files: --dry-run lists only the old one; then removes it."""
        old, new = self._aged("old", 40), self._aged("new", 5)
        rc, out, err = self.main("purge", "--older-than", "30", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would remove: old", out)
        self.assertNotIn("new", out.replace("would remove: old", ""))
        self.assertTrue(old.exists() and new.exists())

        rc, out, err = self.main("purge", "--older-than", "30")
        self.assertEqual(rc, 0, err)
        self.assertIn("removed: old", out)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertEqual(tracker.list_sessions(), ["new"])

    def test_purge_session_filter_and_json(self):
        a, b = self._aged("a", 40), self._aged("b", 40)
        rc, out, _ = self.main("purge", "--older-than", "30", "--session", "a",
                               "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual([f["session"] for f in data["files"]], ["a"])
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())

    def test_purge_requires_days(self):
        self._aged("old", 40)
        rc, _, err = self.main("purge")
        self.assertEqual(rc, 2)
        self.assertIn("--older-than", err)
        for bad in ("0", "-3"):
            rc, _, _ = self.main("purge", "--older-than", bad)
            self.assertEqual(rc, 2)
        self.assertEqual(tracker.list_sessions(), ["old"])

    def test_purge_retention_days_config(self):
        old, new = self._aged("old", 40), self._aged("new", 5)
        (self.home / "config.json").write_text('{"retention_days": 30}',
                                               encoding="utf-8")
        self.assertEqual(tracker.load_config(), {"retention_days": 30})
        rc, out, _ = self.main("purge", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("would remove: old", out)
        self.assertTrue(old.exists())

    def test_record_never_purges(self):
        """Nothing is deleted implicitly, even with retention_days configured."""
        old = self._aged("old", 400)
        (self.home / "config.json").write_text('{"retention_days": 1}',
                                               encoding="utf-8")
        tracker.record(kind="x", kept_tokens=1, session="fresh")
        self.main("report")
        self.main("sessions")
        self.assertTrue(old.exists())

    def test_bad_config_is_empty(self):
        (self.home / "config.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(tracker.load_config(), {})


class TestHookPayloadSession(_TrackerCase):
    def test_tm11_hook_payload_session_id_contained(self):
        """Hooks use the payload session_id, sanitized like every other id."""
        payload = {"session_id": "../../hooked", "tool_name": "Bash",
                   "tool_response": "hello world output"}
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "hooks" / "hook_record.py")],
            input=json.dumps(payload).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120)
        self.assertEqual(proc.returncode, 0)
        sid = tracker.safe_session_id("../../hooked")
        self.assertEqual(tracker.list_sessions(), [sid])
        self.assertEqual(self.jsonl_outside_sessions(), [])


if __name__ == "__main__":
    unittest.main()
