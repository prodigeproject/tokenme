"""P3-3: recall store hardening and the shared redactor.

  * ids that are not ^[0-9a-f]{16,64}$ exit 2 before any file system access
    (the TM-11 traversal class for recall ids);
  * byte-exact round trip (BOM, CRLF, invalid UTF-8) and exact --lines slices;
  * a tampered blob exits 3 with 'corrupt' and prints nothing;
  * over a cap, or when a write fails, nothing is applied and no partial
    file remains;
  * after 12 secret-shaped fixtures, no secret string is anywhere under
    TOKENME_HOME (recall store, tracker JSONL, support bundle);
  * 8 processes storing identical content leave exactly 1 entry, verified
    by every reader; POSIX modes are 0700/0600.
"""
from __future__ import annotations

import builtins
import contextlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from ._compsupport import ROOT, HomeMixin, cargo_output, pytest_v_output, run_cli, sandbox_env

from tokenme import cli, compress as tc, doctor, layer4, tracker  # noqa: E402
from tokenme.compress import recall  # noqa: E402

BAD_IDS = ["../x", "C:\\Windows\\System32\\drivers\\etc\\hosts", "ab/../../c", "AB12",
           "AB12CD34EF56AB78", "/etc/passwd", "0123456789abcde", "0123456789abcdef/..",
           "0123456789abcdef\x00", "0" * 65, " 0123456789abcdef"]

SECRETS = [
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gunVTLw\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n-----END OPENSSH PRIVATE KEY-----",
    "AKIAQ3EGTRZ7XK2PLM4N",
    "ghp_Zq8rT4vLm2Xp9Wc6Ny1Hb5Ks3Df7Gj0Ra2Ue",
    "github_pat_11ABCDEFG0aBcDeFgHiJkL_MnOpQrStUvWxYz0123456789AbCdEfGhIjKlMnOpQr",
    "xoxb-2048-4096-Qz8RtY7uIo6PaS5dF",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "sk-ant-api03-Xk2Lm9Pq4Rs7Tv1Wx3Yz5Ab8Cd0Ef6Gh",
    "https://deploy:Hx7!kq2Vz9mP@registry.internal.example/v2/",
    "password=Tr0ub4dor&3xtra",
    'api_key: "9f8e7d6c5b4a39281706f5e4d3c2b1a0Zz"',
    "Zx9Qv2Lr7Tp4Wn8Ks1Hb6Md3Jf5Gc0Ya2UeXo7RiP3s",
]
# the part of each fixture that must never be stored
NEEDLES = ["MIIEpAIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gunVTLw",
           "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW",
           "AKIAQ3EGTRZ7XK2PLM4N", "ghp_Zq8rT4vLm2Xp9Wc6Ny1Hb5Ks3Df7Gj0Ra2Ue",
           "github_pat_11ABCDEFG0aBcDeFgHiJkL_MnOpQrStUvWxYz0123456789AbCdEfGhIjKlMnOpQr",
           "xoxb-2048-4096-Qz8RtY7uIo6PaS5dF",
           "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "sk-ant-api03-Xk2Lm9Pq4Rs7Tv1Wx3Yz5Ab8Cd0Ef6Gh",
           "Hx7!kq2Vz9mP", "Tr0ub4dor&3xtra", "9f8e7d6c5b4a39281706f5e4d3c2b1a0Zz",
           "Zx9Qv2Lr7Tp4Wn8Ks1Hb6Md3Jf5Gc0Ya2UeXo7RiP3s"]


class FsProbe:
    """Record every path the code under test opens, lists, stats or writes."""

    NAMES = ("open", "listdir", "scandir", "stat", "lstat", "utime", "replace", "rename",
             "remove", "unlink", "mkdir", "rmdir")

    def __init__(self):
        self.paths = []

    def _wrap(self, orig):
        def w(path, *a, **k):
            if not isinstance(path, int):
                self.paths.append(os.fspath(path))
            return orig(path, *a, **k)
        return w

    def __enter__(self):
        self._stack = contextlib.ExitStack()
        w_open = self._wrap(builtins.open)
        self._stack.enter_context(mock.patch.object(builtins, "open", w_open))
        self._stack.enter_context(mock.patch.object(io, "open", w_open))
        for name in self.NAMES:
            self._stack.enter_context(mock.patch.object(os, name, self._wrap(getattr(os, name))))
        return self

    def __exit__(self, *exc):
        self._stack.close()
        return False


def _cli_inproc(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(list(argv))
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


class TestRecallIds(HomeMixin, unittest.TestCase):

    def test_tm11_recall_ids_cannot_traverse(self):
        res = self.run_c(cargo_output(), "cargo test", 101)
        self.assertTrue(res.applied, res.reason)
        for rid in BAD_IDS:
            with self.subTest(rid=rid):
                with FsProbe() as probe:
                    rc, out, err = _cli_inproc(["recall", rid])
                self.assertEqual(rc, 2, err)
                self.assertEqual(out, "")
                self.assertEqual(probe.paths, [], "file system touched for a bad id")
        rdir = os.path.normcase(os.path.realpath(os.path.join(self.home, "recall")))
        with FsProbe() as probe:
            rc, out, err = _cli_inproc(["recall", res.recall_id, "--lines", "2:3"])
        self.assertEqual(rc, 0, err)
        self.assertTrue(probe.paths)
        for p in probe.paths:
            p = os.path.normcase(os.path.realpath(os.path.abspath(p)))
            self.assertTrue(p == rdir or p.startswith(rdir + os.sep), p)

    def test_unknown_and_ambiguous_ids_exit_2(self):
        res = self.run_c(cargo_output(), "cargo test", 101)
        self.assertEqual(_cli_inproc(["recall", "f" * 16])[0], 2)
        # a second blob sharing the 16-hex handle: the handle is now ambiguous
        sha = next(pathlib.Path(self.home, "recall").rglob("*.bin")).stem
        twin = pathlib.Path(self.home, "recall", sha[:2], sha[:16] + "0" * 48 + ".bin")
        twin.write_bytes(b"x")
        rc, _, err = _cli_inproc(["recall", res.recall_id])
        self.assertEqual(rc, 2)
        self.assertIn("ambiguous", err)
        self.assertEqual(_cli_inproc(["recall", sha])[0], 0)   # the full sha still works

    def test_handle_collision_fails_closed(self):
        raw = cargo_output().encode()
        handle, sha = recall.handle_for(raw)
        d = pathlib.Path(self.home, "recall", sha[:2])
        d.mkdir(parents=True)
        (d / (handle + "f" * 48 + ".bin")).write_bytes(b"other content")
        out, res = tc.compress_bytes(raw, "cargo test", 101, home=self.home)
        self.assertFalse(res.applied)
        self.assertEqual(res.reason, "recall_id_collision")
        self.assertEqual(out, raw)
        self.assertFalse((d / (sha + ".bin")).exists())


class TestRoundTrip(HomeMixin, unittest.TestCase):

    def test_byte_exact_roundtrip_and_line_slices(self):
        raw = (b"\xef\xbb\xbf" + cargo_output().replace("\n", "\r\n").encode()
               + b"mixed \xff\xfe\x80 bytes\nlast line without newline")
        base = os.path.join(self.home, "cli")
        cp = run_cli(["compress", "--command", "cargo test", "--exit-code", "101", "--stats"],
                     base, stdin=raw)
        stats = json.loads(cp.stderr.decode().strip().splitlines()[-1])
        self.assertTrue(stats["applied"], stats)
        rid = stats["recall_id"]
        self.assertEqual(run_cli(["recall", rid], base).stdout, raw)
        pieces = raw.split(b"\n")
        pieces = [p + b"\n" for p in pieces[:-1]] + [pieces[-1]]
        for a, b in ((1, 1), (2, 5), (90, 120), (len(pieces) - 1, len(pieces))):
            cp = run_cli(["recall", rid, "--lines", "%d:%d" % (a, b)], base)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertEqual(cp.stdout, b"".join(pieces[a - 1:b]))

    def test_tampered_blob_exits_3_and_prints_nothing(self):
        base = os.path.join(self.home, "cli")
        cp = run_cli(["compress", "--command", "cargo test", "--exit-code", "101", "--stats"],
                     base, stdin=cargo_output().encode())
        rid = json.loads(cp.stderr.decode().strip().splitlines()[-1])["recall_id"]
        blob = next(pathlib.Path(base, "tokenme-home", "recall").rglob("*.bin"))
        data = bytearray(blob.read_bytes())
        data[100] ^= 1
        blob.write_bytes(bytes(data))
        cp = run_cli(["recall", rid], base)
        self.assertEqual(cp.returncode, 3)
        self.assertEqual(cp.stdout, b"")
        self.assertIn(b"corrupt", cp.stderr)


class TestCapsAndFailures(HomeMixin, unittest.TestCase):

    def _leftovers(self):
        d = pathlib.Path(self.home, "recall")
        return sorted(p.name for p in d.rglob("*") if p.is_file() and p.name != ".lock") \
            if d.exists() else []

    def test_over_the_item_cap_nothing_is_written(self):
        with mock.patch.dict(os.environ, {"TOKENME_RECALL_ITEM_MAX": "1000"}):
            raw = cargo_output()
            res = self.run_c(raw, "cargo test", 101)
        self.assertFalse(res.applied)
        self.assertEqual(res.text, raw)
        self.assertEqual(self._leftovers(), [])

    def test_failed_write_leaves_no_partial_file(self):
        def broken_replace(src, dst, *a, **k):
            raise OSError(28, "No space left on device")
        with mock.patch.object(recall.os, "replace", broken_replace):
            raw = cargo_output()
            res = self.run_c(raw, "cargo test", 101)
        self.assertFalse(res.applied)
        self.assertTrue(res.reason.startswith("recall_io"), res.reason)
        self.assertEqual(res.text, raw)
        self.assertEqual(self._leftovers(), [])

    def test_lru_eviction_and_ttl(self):
        a = cargo_output(n=80).encode()
        b = cargo_output(n=90).encode()
        c = cargo_output(n=100).encode()
        now = time.time()
        ha, _ = recall.store(a, self.home, now=now - 30)
        hb, _ = recall.store(b, self.home, now=now - 20)
        recall.read(ha, home=self.home)               # a is now the most recently used
        cap = str(len(a) + len(b) + len(c) - 1)       # all three do not fit
        with mock.patch.dict(os.environ, {"TOKENME_RECALL_MAX_BYTES": cap}):
            hc, why = recall.store(c, self.home, now=now)
        self.assertEqual(why, "ok")
        self.assertEqual(recall.read(ha, home=self.home), a)
        with self.assertRaises(recall.NotFound):
            recall.read(hb, home=self.home)            # least recently used: evicted
        # TTL: an entry created 8 days ago is dropped by gc
        old = cargo_output(n=70).encode()
        ho, _ = recall.store(old, self.home, now=now - 8 * 86400)
        res = recall.gc(self.home, now=now)
        self.assertGreaterEqual(res["removed"], 1)
        with self.assertRaises(recall.NotFound):
            recall.read(ho, home=self.home)
        self.assertEqual(recall.read(hc, home=self.home), c)

    def test_expired_entry_is_not_served_on_read(self):
        # review: the TTL bounded only gc and later writes, never a read
        now = time.time()
        old = b"old output line\n" * 10
        h, why = recall.store(old, self.home, now=now - 30 * 86400)
        self.assertEqual(why, "ok")
        with self.assertRaises(recall.NotFound) as cm:
            recall.read(h, home=self.home, now=now)
        self.assertIn("expired", str(cm.exception))
        rc, out, err = _cli_inproc(["recall", h])
        self.assertEqual((rc, out), (2, ""))
        # within the TTL it is served; storing it again restarts the TTL
        self.assertEqual(recall.read(h, home=self.home, now=now - 30 * 86400 + 60), old)
        self.assertEqual(recall.store(old, self.home, now=now), (h, "ok"))
        self.assertEqual(recall.read(h, home=self.home, now=now), old)

    def test_purge_holds_the_store_lock(self):
        recall.store(cargo_output().encode(), self.home)
        with mock.patch("tokenme._lock.FileLock.acquire", return_value=False):
            with self.assertRaises(recall.RecallError):
                recall.purge(self.home)
            self.assertEqual(_cli_inproc(["recall", "--purge"])[0], 2)
        self.assertEqual(len(list(pathlib.Path(self.home, "recall").rglob("*.bin"))), 1)
        self.assertEqual(recall.purge(self.home)["removed"], 2)

    def test_gc_and_purge_cli(self):
        self.run_c(cargo_output(), "cargo test", 101)
        self.run_c(pytest_v_output(), "pytest -v", 1)
        stray = pathlib.Path(self.home, "recall", "00")
        stray.mkdir(parents=True, exist_ok=True)
        tmp = stray / ".tmp-abandoned"
        tmp.write_bytes(b"partial")
        os.utime(str(tmp), (time.time() - 7200, time.time() - 7200))
        rc, _, err = _cli_inproc(["recall", "--gc"])
        self.assertEqual(rc, 0, err)
        self.assertFalse(tmp.exists())
        self.assertEqual(len(list(pathlib.Path(self.home, "recall").rglob("*.bin"))), 2)
        rc, _, err = _cli_inproc(["recall", "--purge"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(list(pathlib.Path(self.home, "recall").rglob("*.bin")), [])
        self.assertEqual(_cli_inproc(["recall"])[0], 2)


class TestNoSecretPersisted(HomeMixin, unittest.TestCase):

    def test_twelve_secret_shapes_never_reach_disk(self):
        self.assertEqual(len(SECRETS), 12)
        with mock.patch.dict(os.environ, {"TOKENME_HOME": self.home}):
            for i, s in enumerate(SECRETS):
                with self.subTest(i=i):
                    raw = cargo_output().replace("  left: 1", "  left: " + s, 1)
                    res = self.run_c(raw, "cargo test", 101)
                    if res.applied:     # gate 3 per line: shown, never stored
                        self.assertIn("  left: " + s, res.text)
                    else:
                        self.assertEqual(res.text, raw)
                    tracker.record("tool_call", raw_tokens=10, kept_tokens=5, session="sec-%d" % i,
                                   label="cargo test " + s, metadata={"note": s, "nested": [s]})
                    block = layer4.generate_checkpoint(goal="rotate " + s, done=[s], files=[s],
                                                       decisions=[s], next_step=s)
                    for needle in NEEDLES[i:i + 1]:
                        self.assertNotIn(needle, block)
            report = {"tokenme_version": "x", "python": "x", "platform": "x",
                      "counts": {}, "checks": [{"id": "c%d" % i, "status": "warn", "title": "t",
                                                "detail": "found " + s} for i, s in enumerate(SECRETS)]}
            path = doctor.write_bundle(report)
        self.assertTrue(path.startswith(self.home))
        blobs = b""
        for p in pathlib.Path(self.home).rglob("*"):
            if p.is_file():
                blobs += p.read_bytes() + b"\n"
        sessions = [n for n in os.listdir(os.path.join(self.home, "sessions")) if n.endswith(".jsonl")]
        self.assertEqual(len(sessions), 12)              # every event was written, redacted
        self.assertIn(b"<redacted:", blobs)
        for needle in NEEDLES:
            for enc in (needle.encode("utf-8"), json.dumps(needle)[1:-1].encode("utf-8")):
                self.assertNotIn(enc, blobs, needle[:12])


_STORE_SCRIPT = r"""
import sys
sys.path.insert(0, sys.argv[1])
from tokenme.compress import recall
data = open(sys.argv[3], "rb").read()
handle, why = recall.store(data, sys.argv[2])
assert why == "ok", why
assert recall.read(handle, home=sys.argv[2]) == data
print(handle)
"""


class TestConcurrentStore(HomeMixin, unittest.TestCase):

    def test_eight_processes_one_entry(self):
        data = pytest_v_output().encode()
        src = os.path.join(self.home, "payload.txt")
        with open(src, "wb") as fh:
            fh.write(data)
        env = sandbox_env(os.path.join(self.home, "env"), {"PYTHONDONTWRITEBYTECODE": "1"})
        procs = [subprocess.Popen([sys.executable, "-c", _STORE_SCRIPT, str(ROOT), self.home, src],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
                 for _ in range(8)]
        outs = [p.communicate(timeout=120) for p in procs]
        for p, (out, err) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, err.decode()[-1500:])
        self.assertEqual(len({o.strip() for o, _ in outs}), 1)
        bins = list(pathlib.Path(self.home, "recall").rglob("*.bin"))
        self.assertEqual(len(bins), 1)
        self.assertEqual([p.name for p in pathlib.Path(self.home, "recall").rglob(".tmp-*")], [])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(bins[0].stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(bins[0].parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(pathlib.Path(self.home, "recall").stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
