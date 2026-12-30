"""P0-4: loss-free concurrent ledger appends on Windows and POSIX.

Regression id: TM-14 (PermissionError under contention made the old lock-file
fall through to an unlocked append; events were lost or torn).

The always-on stress test runs 8 processes x 100 events. TOKENME_STRESS=1
adds the full 16 x 400 x ~9 KB acceptance run (repeat with
TOKENME_STRESS_RUNS=N). Children use the multiprocessing 'spawn' start
method on every OS, so the test behaves the same on Windows and POSIX.
Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import multiprocessing as mp
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenme import _lock, cli, tracker  # noqa: E402

_ENV_KEYS = ("TOKENME_HOME", "TOKENME_SESSION", "CLAUDE_CODE_SESSION_ID",
             "CLAUDE_SESSION_ID", "TERM_SESSION_ID")
_PAD = "x" * 9000   # ~9 KB lines, as in the audit repro


# ─── child processes (module level so 'spawn' can import them) ───────────────

def _child_env(home):
    sys.path.insert(0, str(ROOT))
    os.environ["TOKENME_HOME"] = home
    for k in _ENV_KEYS[1:]:
        os.environ.pop(k, None)


def _stress_worker(home, sid, worker, count, start):
    _child_env(home)
    from tokenme import tracker as t
    start.wait(30)
    for i in range(count):
        t.record("note", raw_tokens=10, kept_tokens=4, session=sid,
                 metadata={"w": worker, "i": i, "pad": _PAD})


def _record_once(home, sid, out):
    _child_env(home)
    from tokenme import tracker as t
    t0 = time.monotonic()
    t.record("note", kept_tokens=7, label="while-locked", session=sid)
    out.put(time.monotonic() - t0)


def _hold_and_crash(home, sid, ready):
    _child_env(home)
    from tokenme import _lock as lk, tracker as t
    lock = lk.FileLock(t._lock_path(t._session_path(sid)), timeout=5)
    if lock.acquire():
        ready.set()
        time.sleep(0.2)
    os._exit(1)   # no release, no cleanup: the OS must drop the lock


class _ConcurrencyCase(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in _ENV_KEYS}
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p04-"))
        self.home = str(self.root / "home")
        os.environ["TOKENME_HOME"] = self.home
        self.sdir = tracker.sessions_dir()
        self.ctx = mp.get_context("spawn")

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
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def spills(self, sid):
        return tracker.spill_files(sid)

    def lock_for(self, sid, timeout=1.0):
        return _lock.FileLock(tracker._lock_path(tracker._session_path(sid)), timeout)


class TestStress(_ConcurrencyCase):
    def run_stress(self, procs, count, sid="stress"):
        start = self.ctx.Event()
        ps = [self.ctx.Process(target=_stress_worker,
                               args=(self.home, sid, w, count, start))
              for w in range(procs)]
        for p in ps:
            p.start()
        start.set()
        for p in ps:
            p.join(600)
            self.assertEqual(p.exitcode, 0)
        ev = tracker.load_session(sid)
        self.assertEqual(ev.corrupt_lines, 0)
        self.assertEqual(len(ev), procs * count)
        seen = {(e["metadata"]["w"], e["metadata"]["i"]) for e in ev}
        self.assertEqual(len(seen), procs * count)
        self.assertTrue(all(len(e["metadata"]["pad"]) == len(_PAD) for e in ev))
        return ev

    def test_tm14_parallel_appends_lose_nothing(self):
        """TM-14: 8 x 100 parallel ~9 KB records give 800 events, 0 corrupt."""
        self.run_stress(8, 100)

    @unittest.skipUnless(os.environ.get("TOKENME_STRESS") == "1",
                         "set TOKENME_STRESS=1 for the 16 x 400 acceptance run")
    def test_tm14_stress_16x400(self):
        """TM-14 acceptance: 16 x 400 give exactly 6,400 events, 0 corrupt."""
        for run in range(int(os.environ.get("TOKENME_STRESS_RUNS", "1"))):
            with self.subTest(run=run):
                self.run_stress(16, 400, sid=f"stress{run}")


class TestLockBehaviour(_ConcurrencyCase):
    def test_tm14_lock_held_record_spills_and_reports(self):
        """TM-14: a record() blocked by a held lock spills within 3.5 s."""
        holder = self.lock_for("held")
        self.assertTrue(holder.acquire())
        try:
            out = self.ctx.Queue()
            p = self.ctx.Process(target=_record_once, args=(self.home, "held", out))
            p.start()
            elapsed = out.get(timeout=60)
            p.join(60)
            self.assertEqual(p.exitcode, 0)
            self.assertLess(elapsed, 3.5)
            self.assertGreaterEqual(elapsed, tracker.LOCK_TIMEOUT - 0.1)
            # never an unlocked append to the shared file
            self.assertFalse(tracker._session_path("held").exists())
            self.assertEqual(len(self.spills("held")), 1)
        finally:
            holder.release()
        self.assertEqual(tracker.list_sessions(), ["held"])
        rc, out_text, _ = self.main("report", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out_text)["sessions"]["held"]["events"], 1)

        rc, _, err = self.main("sessions", "--compact")
        self.assertEqual(rc, 0)
        self.assertIn("compacted 1 spill file(s), 1 event(s) into held", err)
        self.assertEqual(self.spills("held"), [])
        ev = tracker.load_session("held")
        self.assertEqual([e["label"] for e in ev], ["while-locked"])

    def test_tm14_holder_crash_releases_lock(self):
        """TM-14: a lock holder that dies (os._exit) does not block the next record."""
        ready = self.ctx.Event()
        p = self.ctx.Process(target=_hold_and_crash, args=(self.home, "crash", ready))
        p.start()
        self.assertTrue(ready.wait(60))
        p.join(60)
        self.assertEqual(p.exitcode, 1)
        t0 = time.monotonic()
        tracker.record("note", kept_tokens=1, session="crash")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(self.spills("crash"), [])
        self.assertEqual(len(tracker.load_session("crash")), 1)

    def test_tm14_leftover_lock_file_adds_no_delay(self):
        """TM-14: an old-style leftover .lock file no longer costs ~3 s per record."""
        lock = tracker._lock_path(tracker._session_path("left"))
        lock.write_text(str(time.time()))
        t0 = time.monotonic()
        for _ in range(3):
            tracker.record("note", kept_tokens=1, session="left")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(len(tracker.load_session("left")), 3)
        self.assertTrue(lock.exists())   # lock files are never deleted

    def test_tm14_second_handle_in_same_process_is_excluded(self):
        a, b = self.lock_for("same"), self.lock_for("same", timeout=0.1)
        self.assertTrue(a.acquire())
        try:
            self.assertFalse(b.acquire())
        finally:
            a.release()
        self.assertTrue(b.acquire())
        b.release()

    def test_tm14_permission_error_is_contention(self):
        """TM-14: PermissionError on open (delete-pending) retries, never unlocks."""
        real_open = os.open
        calls = []

        def flaky(path, flags, *a):
            if str(path).endswith(".lock") and len(calls) < 3:
                calls.append(path)
                raise PermissionError(13, "Access is denied", str(path))
            return real_open(path, flags, *a)

        with mock.patch.object(_lock.os, "open", side_effect=flaky):
            lock = self.lock_for("perm")
            self.assertTrue(lock.acquire())
            lock.release()
        self.assertEqual(len(calls), 3)

        with mock.patch.object(_lock, "_try_lock", return_value=False), \
                mock.patch.object(tracker, "LOCK_TIMEOUT", 0.05):
            tracker.record("note", kept_tokens=1, session="perm")
        self.assertFalse(tracker._session_path("perm").exists())
        self.assertEqual(len(self.spills("perm")), 1)

    def test_tm14_unusable_lock_file_spills(self):
        with mock.patch.object(_lock.FileLock, "acquire",
                               side_effect=IsADirectoryError(21, "is a directory")):
            tracker.record("note", kept_tokens=1, session="dirlock")
        self.assertEqual(len(self.spills("dirlock")), 1)
        self.assertEqual(len(tracker.load_session("dirlock")), 1)

    def test_tm14_other_lock_errors_propagate(self):
        with mock.patch.object(_lock.os, "open",
                               side_effect=FileNotFoundError(2, "gone")):
            with self.assertRaises(FileNotFoundError):
                self.lock_for("nodir").acquire()


class TestSpillFiles(_ConcurrencyCase):
    def spill(self, sid, event):
        return tracker._write_spill(tracker._session_path(sid),
                                    tracker._encode_line(event))

    def test_tm14_spills_merge_in_ts_order(self):
        tracker._append_bytes(tracker._session_path("m"),
                              tracker._encode_line({"ts": 1.0, "label": "a"})
                              + tracker._encode_line({"ts": 3.0, "label": "c"}))
        self.spill("m", {"ts": 2.0, "label": "b"})
        self.spill("m", {"ts": 0.5, "label": "first"})
        self.assertEqual([e["label"] for e in tracker.load_session("m")],
                         ["first", "a", "b", "c"])
        self.assertEqual(tracker.list_sessions(), ["m"])
        res = tracker.compact_spills()
        self.assertEqual(res, [{"session": "m", "spill_files": 2, "events": 2,
                                "compacted": True}])
        self.assertEqual(sorted(e["label"] for e in tracker.load_session("m")),
                         ["a", "b", "c", "first"])
        self.assertEqual(tracker.compact_spills(), [])

    def test_tm14_compact_skips_locked_session(self):
        self.spill("busy", {"ts": 1.0})
        holder = self.lock_for("busy")
        self.assertTrue(holder.acquire())
        try:
            res = tracker.compact_spills(timeout=0.05)
        finally:
            holder.release()
        self.assertEqual(res[0]["compacted"], False)
        self.assertEqual(len(self.spills("busy")), 1)

    def test_tm14_compact_does_not_glue_onto_torn_line(self):
        tracker._session_path("torn").write_bytes(b'{"ts": 1.0}\n{"ts": 2')
        self.spill("torn", {"ts": 3.0, "label": "ok"})
        tracker.compact_spills("torn")
        ev = tracker.load_session("torn")
        self.assertEqual(ev.corrupt_lines, 1)
        self.assertEqual([e.get("label") for e in ev], [None, "ok"])

    def test_tm14_surrogate_label_stays_valid_utf8(self):
        tracker.record("note", kept_tokens=1, label="bad \udc80", session="sur")
        ev = tracker.load_session("sur")
        self.assertEqual(ev.corrupt_lines, 0)
        self.assertEqual(ev[0]["label"], "bad \udc80")

    def test_tm14_purge_covers_spill_files(self):
        self.spill("old", {"ts": 1.0})
        tracker.record("note", kept_tokens=1, session="old")
        past = time.time() - 40 * 86400
        for p in [tracker._session_path("old")] + self.spills("old"):
            os.utime(str(p), (past, past))
        items = tracker.purge(30)
        self.assertEqual(len(items), 2)
        self.assertTrue(all(it["removed"] for it in items))
        self.assertEqual(tracker.list_sessions(), [])


if __name__ == "__main__":
    unittest.main()
