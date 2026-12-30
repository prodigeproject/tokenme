"""Append-only, hash-chained attempts ledger for benchmark runs (P2-1).

A result root holds:
  attempts.jsonl   one line per attempt (cell, attempt number, status,
                   usage, cost); never rewritten
  events.jsonl     run-level events (run_start, budget_stop, run_end, ...)
  .lock            held (OS lock) by the one runner writing this root

Every line is a JSON object with
  seq          1-based line number
  prev_sha256  line_sha256 of the previous line ("0" * 64 on line 1)
  line_sha256  sha256 of the canonical JSON of the record without this key
so editing any line breaks its own hash, and dropping or reordering lines
breaks the next line's prev_sha256. `verify` names the first bad line.

Head anchor: every runner event records attempts_count and
attempts_head_sha256 (the attempts chain at that moment). verify_root checks
the attempts chain still reaches the last anchor, and after a run_end that
no attempt follows it, so dropping trailing attempts is detected. Truncating
both files together to an earlier consistent state is not detectable from
the root alone; keep a copy of events.jsonl elsewhere for that.

Confirmatory roots (P4-1): the earliest attempt of a CONFIRMATORY run must
start after the prereg commit time its run-<id>.json records; a run the
chained records call CONFIRMATORY must have such a manifest.

Result files are write-once: write_once() opens with O_CREAT | O_EXCL, so an
existing artifact is never overwritten (a retry is a new attempt directory).

Usage:
  python bench/ledger.py verify RESULT_ROOT_OR_JSONL     exit 0 ok, 1 broken, 2 usage
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

GENESIS = "0" * 64
ATTEMPTS = "attempts.jsonl"
EVENTS = "events.jsonl"
LOCK = ".lock"


class LockHeld(RuntimeError):
    """Another process holds the result root's lock."""


class LedgerError(ValueError):
    """A ledger file is broken; .line is the 1-based line number."""

    def __init__(self, line, message):
        super().__init__("line %d: %s" % (line, message))
        self.line = line


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text_file(path) -> str:
    """sha256 of a text file with CRLF normalised to LF, so a hash recorded on
    one OS or checkout (core.autocrlf) matches on another."""
    with open(path, "rb") as f:
        return sha256_bytes(f.read().replace(b"\r\n", b"\n"))


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def line_hash(record: dict) -> str:
    return sha256_bytes(canonical({k: v for k, v in record.items() if k != "line_sha256"}))


# --------------------------------------------------------------------------
# Lock
# --------------------------------------------------------------------------

class RootLock:
    """Non-blocking exclusive OS lock on <root>/.lock (released if the holder dies)."""

    def __init__(self, root):
        self.root = os.fspath(root)
        self.path = os.path.join(self.root, LOCK)
        self.fd = None

    def acquire(self):
        os.makedirs(self.root, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LockHeld("result root is locked by another runner: %s" % self.path)
        self.fd = fd
        return self

    def release(self):
        if self.fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self.fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


# --------------------------------------------------------------------------
# Chain
# --------------------------------------------------------------------------

def read_records(path):
    """Parsed records of a ledger file ([] when it does not exist). No checks."""
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "rb") as f:
        for raw in f:
            if raw.strip():
                out.append(json.loads(raw.decode("utf-8")))
    return out


def verify_file(path):
    """Check the chain of one ledger file; returns the record count or raises LedgerError."""
    if not os.path.exists(path):
        return 0
    prev = GENESIS
    n = 0
    with open(path, "rb") as f:
        data = f.read()
    if data and not data.endswith(b"\n"):
        lines = data.split(b"\n")
        raise LedgerError(len(lines), "torn final line (no newline)")
    for i, raw in enumerate(data.split(b"\n")[:-1], start=1):
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise LedgerError(i, "not valid JSON")
        if not isinstance(rec, dict):
            raise LedgerError(i, "not a JSON object")
        if rec.get("seq") != i:
            raise LedgerError(i, "seq is %r, expected %d" % (rec.get("seq"), i))
        if rec.get("line_sha256") != line_hash(rec):
            raise LedgerError(i, "content does not match its line_sha256 (line altered)")
        if rec.get("prev_sha256") != prev:
            raise LedgerError(i, "prev_sha256 does not match line %d (line removed, "
                                 "inserted or reordered)" % (i - 1))
        prev = rec["line_sha256"]
        n = i
    return n


class Ledger:
    """Appender for one chained JSONL file. Callers hold the root lock."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self._seq = None
        self._prev = None

    def _tail(self):
        if self._seq is None:
            self._seq = verify_file(self.path)
            if self._seq:
                self._prev = read_records(self.path)[-1]["line_sha256"]
            else:
                self._prev = GENESIS
        return self._seq, self._prev

    def append(self, record: dict) -> dict:
        seq, prev = self._tail()
        rec = dict(record)
        for k in ("seq", "prev_sha256", "line_sha256"):
            rec.pop(k, None)
        rec["seq"] = seq + 1
        rec["prev_sha256"] = prev
        rec["line_sha256"] = line_hash(rec)
        data = canonical(rec) + b"\n"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
                     0o644)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._seq, self._prev = rec["seq"], rec["line_sha256"]
        return rec


def write_once(path, data) -> str:
    """Create *path* with *data* (bytes or str); FileExistsError if it exists. Returns sha256."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    os.makedirs(os.path.dirname(os.fspath(path)) or ".", exist_ok=True)
    fd = os.open(os.fspath(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return sha256_bytes(data)


def head(path):
    """(record count, line_sha256 of the last line or GENESIS) of a ledger file."""
    recs = read_records(path)
    return len(recs), (recs[-1]["line_sha256"] if recs else GENESIS)


def check_anchor(root):
    """Raise LedgerError (file attempts.jsonl) when the attempts chain no longer
    reaches the head recorded by the last anchored event (P2-1 review)."""
    events = read_records(os.path.join(root, EVENTS))
    anchored = [e for e in events if "attempts_count" in e]
    if not anchored:
        return
    last = anchored[-1]
    recs = read_records(os.path.join(root, ATTEMPTS))
    n = int(last["attempts_count"])
    err = None
    if len(recs) < n:
        err = LedgerError(len(recs) + 1, "attempts.jsonl has %d record(s) but event %d "
                          "(%s) anchored %d: trailing lines removed"
                          % (len(recs), last.get("seq", 0), last.get("kind"), n))
    elif n and recs[n - 1].get("line_sha256") != last.get("attempts_head_sha256"):
        err = LedgerError(n, "does not match the head anchored by event %d (%s)"
                          % (last.get("seq", 0), last.get("kind")))
    elif last.get("kind") == "run_end" and events[-1] is last and len(recs) > n:
        err = LedgerError(n + 1, "attempt written after run_end (event %d)"
                          % last.get("seq", 0))
    if err is not None:
        err.file = ATTEMPTS
        raise err


def _utc_key(text):
    """Sortable UTC key of an ISO 8601 timestamp ('...Z' or '+HH:MM')."""
    import datetime as _dt
    t = str(text).strip().replace("Z", "+00:00")
    main, off = t, "+00:00"
    for ch in "+-":
        i = t.rfind(ch)
        if i > 10:
            main, off = t[:i], t[i:]
            break
    if "." in main:
        head, _, frac = main.partition(".")
        main = "%s.%s" % (head, (frac + "000000")[:6])
    dt = _dt.datetime.fromisoformat(main + off)
    return dt.astimezone(_dt.timezone.utc).replace(tzinfo=None)


def _ledger_err(line, msg):
    err = LedgerError(line, msg)
    err.file = ATTEMPTS
    return err


def check_prereg_time(root):
    """Raise LedgerError (file attempts.jsonl) when a confirmatory run's
    earliest attempt did not start after its prereg commit (P4-1). The commit
    time is the one the runner recorded in run-<id>.json; `bench/prereg.py
    timeline` re-derives it from git and checks ancestry too.

    Fails closed: a run whose hash-chained attempts or events say CONFIRMATORY
    needs a readable CONFIRMATORY manifest with a parseable prereg_commit_utc,
    and an unreadable run-*.json is an error, not a skip (TM P4-1 review)."""
    if not os.path.isdir(root):
        return
    recs = read_records(os.path.join(root, ATTEMPTS))
    chained = {r.get("run_id") for r in recs + read_records(os.path.join(root, EVENTS))
               if r.get("mode") == "CONFIRMATORY"}
    manifests = {}
    for name in sorted(os.listdir(root)):
        if not (name.startswith("run-") and name.endswith(".json")):
            continue
        try:
            with open(os.path.join(root, name), encoding="utf-8") as f:
                man = json.load(f)
        except (OSError, ValueError) as exc:
            raise _ledger_err(1, "run manifest %s is unreadable (%s)" % (name, exc))
        if not isinstance(man, dict):
            raise _ledger_err(1, "run manifest %s is not a JSON object" % name)
        manifests[man.get("run_id")] = (name, man)
    for run_id in sorted(chained, key=str):
        name, man = manifests.get(run_id, (None, None))
        if man is None:
            raise _ledger_err(1, "run %s is CONFIRMATORY in the ledger but has no run "
                                 "manifest" % run_id)
        if man.get("mode") != "CONFIRMATORY":
            raise _ledger_err(1, "run %s is CONFIRMATORY in the ledger but %s says mode %r"
                              % (run_id, name, man.get("mode")))
    for run_id, (name, man) in sorted(manifests.items(), key=lambda kv: str(kv[0])):
        if man.get("mode") != "CONFIRMATORY":
            continue
        when = man.get("prereg_commit_utc")
        if not when:
            raise _ledger_err(1, "%s is CONFIRMATORY but records no prereg_commit_utc" % name)
        try:
            when_key = _utc_key(when)
        except (TypeError, ValueError):
            raise _ledger_err(1, "%s records an unparseable prereg_commit_utc %r" % (name, when))
        # attempts are appended as they finish (thread pool), so the earliest
        # start is the minimum, not the first record
        first = None
        for i, r in enumerate(recs, start=1):
            if r.get("run_id") != run_id or not r.get("started_utc"):
                continue
            try:
                key = _utc_key(r["started_utc"])
            except (TypeError, ValueError):
                raise _ledger_err(i, "unparseable started_utc %r" % (r["started_utc"],))
            if first is None or key < first[0]:
                first = (key, i, r["started_utc"])
        if first is not None and first[0] <= when_key:
            raise _ledger_err(first[1], "earliest attempt started %s, not after the prereg "
                                        "commit (%s, %s)" % (first[2], when, name))


def verify_root(root):
    """{file: record count} for a result root; raises LedgerError (with .file)."""
    out = {}
    for name in (ATTEMPTS, EVENTS):
        path = os.path.join(root, name)
        try:
            out[name] = verify_file(path)
        except LedgerError as exc:
            exc.file = name
            raise
    check_anchor(root)
    check_prereg_time(root)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "verify":
        print("usage: ledger.py verify RESULT_ROOT_OR_JSONL", file=sys.stderr)
        return 2
    target = argv[1]
    try:
        if os.path.isdir(target) and not os.path.exists(os.path.join(target, ATTEMPTS)):
            subs = sorted(d for d in os.listdir(target)
                          if os.path.isfile(os.path.join(target, d, ATTEMPTS)))
            if not subs:
                print("no %s in %s or its subdirectories" % (ATTEMPTS, target),
                      file=sys.stderr)
                return 2
            counts = {}
            for d in subs:      # a result tree (bench/results/dev/<host>/): every root
                try:
                    for name, n in verify_root(os.path.join(target, d)).items():
                        counts["%s/%s" % (d, name)] = n
                except LedgerError as exc:
                    exc.file = "%s/%s" % (d, getattr(exc, "file", ATTEMPTS))
                    raise
        elif os.path.isdir(target):
            counts = verify_root(target)
            if not counts.get(ATTEMPTS) and not os.path.exists(os.path.join(target, ATTEMPTS)):
                print("no %s in %s" % (ATTEMPTS, target), file=sys.stderr)
                return 2
        elif os.path.isfile(target):
            counts = {os.path.basename(target): verify_file(target)}
        else:
            print("not found: %s" % target, file=sys.stderr)
            return 2
    except LedgerError as exc:
        name = getattr(exc, "file", os.path.basename(target))
        print("BROKEN %s %s" % (name, exc))
        return 1
    for name, n in sorted(counts.items()):
        print("OK %s: %d record(s), chain intact" % (name, n))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
