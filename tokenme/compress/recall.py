"""Content-addressed recall store for elided output (P3-3).

Layout under $TOKENME_HOME/recall/:

  <2 hex>/<64 hex>.bin    the raw bytes, named by their sha256; its mtime is
                          the creation time (TTL)
  <2 hex>/<64 hex>.meta   JSON {sha256, size, created}; its mtime is the
                          last access (LRU)
  <2 hex>/.tmp-*          in-flight writes (renamed into place, or removed)
  .lock                   advisory lock held while storing or collecting

The model-facing handle is the first 16 hex characters (64 bits) of the
sha256. Every id is checked against ^[0-9a-f]{16,64}$ before any file
system access, so an id can never name a path outside recall/ (the TM-11
traversal class). Two different contents that share a handle fail closed:
the second is not stored and its output stays raw.

Writes are atomic (temp file in the same directory, then os.replace) and
read back and checked against the sha256; every read re-verifies. Limits:
RECALL_ITEM_MAX per item, RECALL_TOTAL_MAX in total (least recently used
entries are evicted on write), RECALL_TTL_DAYS since creation. The TTL is
also enforced on read: an expired entry is not served, even before a write
or gc removes it. Content tokenme.redact flags is never stored.

On POSIX the directories are created 0700 and the files 0600. On Windows
the store relies on the ACL of the user profile (docs/THREAT_MODEL.md).
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from typing import List, Optional, Tuple

from tokenme import _lock, redact

RECALL_ITEM_MAX = 8 * 1024 * 1024
RECALL_TOTAL_MAX = 256 * 1024 * 1024
RECALL_TTL_DAYS = 7.0
HANDLE_LEN = 16
ENV_ITEM_MAX = "TOKENME_RECALL_ITEM_MAX"
ENV_TOTAL_MAX = "TOKENME_RECALL_MAX_BYTES"
ENV_TTL_DAYS = "TOKENME_RECALL_TTL_DAYS"

ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_SUB_RE = re.compile(r"^[0-9a-f]{2}$")
_LINES_RE = re.compile(r"^(\d*):(\d*)$")
_POSIX = os.name != "nt"


class RecallError(Exception):
    """A recall that cannot be served. exit_code: 2 input, 3 corrupt."""
    exit_code = 2


class BadId(RecallError):
    pass


class NotFound(RecallError):
    pass


class Corrupt(RecallError):
    exit_code = 3


def _env_number(name: str, default):
    try:
        value = type(default)(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def limits() -> Tuple[int, int, float]:
    return (_env_number(ENV_ITEM_MAX, RECALL_ITEM_MAX), _env_number(ENV_TOTAL_MAX, RECALL_TOTAL_MAX),
            _env_number(ENV_TTL_DAYS, RECALL_TTL_DAYS))


def recall_dir(home=None) -> str:
    if home is None:
        from tokenme import tracker
        home = str(tracker.home())
    return os.path.join(str(home), "recall")


def handle_for(raw: bytes) -> Tuple[str, str]:
    """(handle, sha256) of *raw*."""
    sha = hashlib.sha256(raw).hexdigest()
    return sha[:HANDLE_LEN], sha


def valid_id(rid) -> bool:
    return isinstance(rid, str) and ID_RE.match(rid) is not None


# `tokenme recall <id>` as an agent runs it: a launcher path, `python -m
# tokenme`, `.exe`/`.cmd`, flags after the id. Used by the harm proxy and
# the recall-cost metric (P3-5, P3-6); the id is still checked by valid_id.
_RECALL_CMD_RE = re.compile(
    r"(?:^|[\s;&|(])(?:\S*[\\/])?tokenme(?:\.exe|\.cmd|\.ps1)?['\"]?\s+recall\s+"
    r"['\"]?([0-9a-f]{16,64})(?![0-9A-Za-z])")


def recall_id_in_command(command) -> Optional[str]:
    """The recall id a `tokenme recall <id>` command line asks for, else None."""
    if not isinstance(command, str) or "recall" not in command:
        return None
    m = _RECALL_CMD_RE.search(command[:4096])
    return m.group(1) if m and valid_id(m.group(1)) else None


def _mkdir_private(path: str) -> None:
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
    if _POSIX:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _sha_file(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _write_atomic(directory: str, target: str, data: bytes, sync: bool = True) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            if sync:
                fh.flush()
                os.fsync(fh.fileno())
        if _POSIX:
            os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _remove(*paths: str) -> None:
    for p in paths:
        try:
            os.unlink(p)
        except OSError:
            pass


def _entries(d: str) -> List[dict]:
    """Every stored entry: {sha, bin, meta, size, created, used}.

    created is the .bin mtime (written once, never modified); used is the
    .meta mtime (touched on every hit and read). A missing .meta counts as
    never used. Only directory listings and stats: no file is opened."""
    out: List[dict] = []
    try:
        subs = sorted((e for e in os.scandir(d) if e.is_dir() and _SUB_RE.match(e.name)),
                      key=lambda e: e.name)
    except OSError:
        return out
    for sub in subs:
        try:
            names = {e.name: e for e in os.scandir(sub.path)}
        except OSError:
            continue
        for name in sorted(names):
            if not name.endswith(".bin") or not _SHA_RE.match(name[:-4]):
                continue
            sha = name[:-4]
            meta = names.get(sha + ".meta")
            try:
                st = names[name].stat()
                used = meta.stat().st_mtime if meta is not None else 0.0
            except OSError:
                continue
            out.append({"sha": sha, "bin": names[name].path,
                        "meta": os.path.join(sub.path, sha + ".meta"), "size": st.st_size,
                        "created": st.st_mtime, "used": used})
    return out


def _evict(d: str, need: int, total_max: int, ttl_days: float, now: float) -> int:
    """Drop expired entries, then least recently used ones until *need* more
    bytes fit under *total_max*. Returns the number of entries removed."""
    removed = 0
    keep: List[dict] = []
    for e in _entries(d):
        if now - e["created"] > ttl_days * 86400:
            _remove(e["bin"], e["meta"])
            removed += 1
        else:
            keep.append(e)
    used = sum(e["size"] for e in keep)
    for e in sorted(keep, key=lambda e: (e["used"], e["sha"])):
        if used + need <= total_max:
            break
        _remove(e["bin"], e["meta"])
        used -= e["size"]
        removed += 1
    return removed


def store(raw: bytes, home=None, now: Optional[float] = None,
          clean_text: Optional[str] = None) -> Tuple[Optional[str], str]:
    """Persist *raw*; returns (handle, 'ok') or (None, reason). Fails closed:
    nothing is written for a secret, an item over the cap, a handle
    collision or a lock that cannot be taken. *clean_text* is a text the
    caller already scanned and found free of secrets: the scan is skipped
    only when *raw* is exactly that text, and runs in every other case."""
    decoded = raw.decode("utf-8", "replace")
    if decoded != clean_text and redact.has_secret(decoded):
        return None, "secret"
    item_max, total_max, ttl_days = limits()
    if len(raw) > item_max:
        return None, "recall_item_cap"
    if len(raw) > total_max:
        return None, "recall_total_cap"
    handle, sha = handle_for(raw)
    now = time.time() if now is None else now
    d = recall_dir(home)
    sd = os.path.join(d, sha[:2])
    b = os.path.join(sd, sha + ".bin")
    m = os.path.join(sd, sha + ".meta")
    try:
        _mkdir_private(d)
        lock = _lock.FileLock(os.path.join(d, ".lock"))
        if not lock.acquire():
            return None, "recall_busy"
        try:
            _mkdir_private(sd)
            for name in os.listdir(sd):
                if name.startswith(handle) and name.endswith(".bin") and name != sha + ".bin":
                    return None, "recall_id_collision"
            if os.path.isfile(b) and _sha_file(b) == sha:
                if now - os.path.getmtime(b) > ttl_days * 86400:
                    os.utime(b, (now, now))   # stored again: a new TTL
                if not os.path.isfile(m):
                    _write_atomic(sd, m, _meta(sha, len(raw), now), sync=False)
                os.utime(m, (now, now))
                return handle, "ok"
            _evict(d, len(raw), total_max, ttl_days, now)
            _mkdir_private(sd)   # eviction may not remove it, but be sure
            _write_atomic(sd, b, raw)
            os.utime(b, (now, now))      # created, for the TTL
            _write_atomic(sd, m, _meta(sha, len(raw), now), sync=False)
            os.utime(m, (now, now))      # last used, for LRU
            if _sha_file(b) != sha:
                _remove(b, m)
                return None, "recall_verify_failed"
            return handle, "ok"
        finally:
            lock.release()
    except OSError as exc:
        _remove(b, m)
        return None, "recall_io:%s" % exc.__class__.__name__


def _meta(sha: str, size: int, now: float) -> bytes:
    return (json.dumps({"sha256": sha, "size": size, "created": round(now, 3)},
                       sort_keys=True) + "\n").encode("utf-8")


def _find(rid: str, home=None) -> str:
    if not valid_id(rid):
        raise BadId("invalid recall id (expected 16-64 lowercase hex characters)")
    sd = os.path.join(recall_dir(home), rid[:2])
    try:
        names = os.listdir(sd)
    except OSError:
        raise NotFound("no such recall id")
    hits = sorted(n for n in names if n.endswith(".bin") and n.startswith(rid)
                  and _SHA_RE.match(n[:-4]))
    if not hits:
        raise NotFound("no such recall id")
    if len(hits) > 1:
        raise NotFound("ambiguous recall id; give more hex characters")
    return os.path.join(sd, hits[0])


def read(rid: str, lines: Optional[str] = None, home=None,
         now: Optional[float] = None) -> bytes:
    """Byte-exact retrieval. *lines* is 'A:B' (1-based, inclusive, either side
    optional). Raises BadId / NotFound (exit 2, also for an entry past its
    TTL) or Corrupt (exit 3)."""
    if lines is not None and not _LINES_RE.match(lines.strip()):
        raise BadId("--lines must be A:B")
    path = _find(rid, home)
    now = time.time() if now is None else now
    try:
        expired = now - os.path.getmtime(path) > limits()[2] * 86400
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise NotFound("no such recall id")
    if expired:
        raise NotFound("recall entry expired (older than the TTL)")
    sha = os.path.basename(path)[:-4]
    if hashlib.sha256(data).hexdigest() != sha:
        raise Corrupt("recall entry corrupt: %s" % sha[:HANDLE_LEN])
    meta = path[:-4] + ".meta"
    try:
        os.utime(meta, None)    # last access, for LRU eviction
    except OSError:
        pass
    if not lines:
        return data
    m = _LINES_RE.match(lines.strip())
    chunks = data.split(b"\n")
    pieces = [c + b"\n" for c in chunks[:-1]] + ([chunks[-1]] if chunks[-1] else [])
    a = int(m.group(1)) if m.group(1) else 1
    b = int(m.group(2)) if m.group(2) else len(pieces)
    if a < 1 or b < a:
        raise BadId("bad line range")
    return b"".join(pieces[a - 1:b])


def gc(home=None, now: Optional[float] = None) -> dict:
    """Remove expired entries, stray temp files and orphans; enforce the cap."""
    d = recall_dir(home)
    if not os.path.isdir(d):
        return {"removed": 0, "entries": 0, "bytes": 0}
    now = time.time() if now is None else now
    _, total_max, ttl_days = limits()
    lock = _lock.FileLock(os.path.join(d, ".lock"))
    if not lock.acquire():
        raise RecallError("recall store is busy; try again")
    try:
        removed = _evict(d, 0, total_max, ttl_days, now)
        for sub in os.listdir(d):
            sd = os.path.join(d, sub)
            if not _SUB_RE.match(sub) or not os.path.isdir(sd):
                continue
            for name in os.listdir(sd):
                p = os.path.join(sd, name)
                orphan = name.endswith(".meta") and not os.path.isfile(p[:-5] + ".bin")
                stale_tmp = name.startswith(".tmp-") and now - os.path.getmtime(p) > 3600
                if orphan or stale_tmp:
                    _remove(p)
                    removed += 1
            try:
                os.rmdir(sd)   # only succeeds when empty
            except OSError:
                pass
        left = _entries(d)
    finally:
        lock.release()
    return {"removed": removed, "entries": len(left), "bytes": sum(e["size"] for e in left)}


def purge(home=None) -> dict:
    """Delete every recall entry (the store directory stays). Holds the store
    lock, so a concurrent store() cannot leave a half-purged entry."""
    d = recall_dir(home)
    removed = 0
    if not os.path.isdir(d):
        return {"removed": 0}
    lock = _lock.FileLock(os.path.join(d, ".lock"))
    if not lock.acquire():
        raise RecallError("recall store is busy; try again")
    try:
        for sub in os.listdir(d):
            sd = os.path.join(d, sub)
            if not _SUB_RE.match(sub) or not os.path.isdir(sd):
                continue
            for name in os.listdir(sd):
                if name.endswith((".bin", ".meta")) or name.startswith(".tmp-"):
                    _remove(os.path.join(sd, name))
                    removed += 1
            try:
                os.rmdir(sd)
            except OSError:
                pass
    finally:
        lock.release()
    return {"removed": removed}


def stats(home=None) -> dict:
    left = _entries(recall_dir(home))
    return {"entries": len(left), "bytes": sum(e["size"] for e in left)}
