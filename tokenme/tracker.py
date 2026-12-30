"""Per-session token tracking and savings storage.

Storage layout (all local, no telemetry):
  ~/.tokenme/
    sessions/<session-id>.jsonl   one JSON event per line

An "event" records a moment where tokens were spent or saved:
  - kind:    tool_call | response | edit | note
  - layer:   1 | 2 | 3 | 4   (which tokenme layer acted)
  - raw:     tokens that WOULD have entered context with no optimization
  - kept:    tokens that actually entered context
  - saved:   raw - kept  (signed; negative means the optimization cost tokens)
  - metric:  the measured surface, never an implicit claim about total usage
  - method:  'tiktoken:<enc>' | '~est' | 'given' | 'provider:<src>'
             'given' = caller supplied raw/kept_tokens directly; no counting done
  - measurement_status: 'measured' | 'unknown_raw' | 'unknown_kept' |
             'transform_pending' | 'transform_unconfirmed' (P3-5: a hook
             rewrite waiting for, or failing, its PostToolBatch containment
             check; neither ever counts as a saving)
  - label:   human tag, e.g. "git diff", "cat config.json"

`raw` is only set when we actually know the un-optimized size. When raw is
unknown we store kept only and never invent a saving. When kept is unknown we
store kept=None ('unknown_kept') and the event is excluded from savings.

Session IDs: an explicit session, else TOKENME_SESSION, the hook payload's
session_id, CLAUDE_CODE_SESSION_ID, CLAUDE_SESSION_ID or TERM_SESSION_ID, else
a per-day bucket "day-YYYYMMDD". Day-bucket mode merges all activity in one
calendar day. Use `is_day_bucket(sid)` to detect it. Every id passes through
safe_session_id(): [A-Za-z0-9_-]{1,64} is kept, anything else is stored as
'h-<sha256[:16]>', so a session file can never land outside sessions_dir().

Session files are never deleted implicitly; purge() (CLI `tokenme purge`)
removes old files on request only.

Appends hold an OS lock on the sidecar '<sid>.lock' (see _lock.py) and write
one complete line with a single os.write on an O_APPEND fd, so parallel hooks
never interleave or lose lines (TM-14). If the lock cannot be taken within
3 s the event goes to its own '<sid>.spill-<pid>-<ns>.jsonl' file instead:
there is never an unlocked append to the shared file and never a dropped
event. load_session() merges spill files (ordered by ts); compact_spills()
(CLI `tokenme sessions --compact`) folds them into the main file.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import _lock, estimate, hostcaps, redact


METRIC_TYPES = (
    "command_output_reduction",
    "assistant_output_reduction",
    "code_output_reduction",
    "context_lifecycle_delta",
    "provider_total_tokens",
    "provider_cost",
    "custom",
)


TRANSFORM_PENDING = "transform_pending"
TRANSFORM_UNCONFIRMED = "transform_unconfirmed"
TRANSFORM_STATUSES = (TRANSFORM_PENDING, TRANSFORM_UNCONFIRMED)


def _default_metric(kind: str, layer: int | None) -> str:
    if layer == 1:
        return "assistant_output_reduction"
    if layer == 2:
        return "code_output_reduction"
    if layer == 3:
        return "command_output_reduction"
    if layer == 4:
        return "context_lifecycle_delta"
    return "custom"


# ─── paths ────────────────────────────────────────────────────────────────────

def home() -> Path:
    base = os.environ.get("TOKENME_HOME")
    return Path(base).expanduser() if base else Path.home() / ".tokenme"


def sessions_dir() -> Path:
    d = home() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_config() -> dict:
    """Read optional ~/.tokenme/config.json (e.g. {"retention_days": 30}).

    A missing or malformed config is an empty dict; it never raises.
    """
    try:
        data = json.loads((home() / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ─── session id ───────────────────────────────────────────────────────────────

_SAFE_SID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Windows device names resolve outside the directory even with an extension
_RESERVED_SID = {"CON", "PRN", "AUX", "NUL"} | {
    f"{d}{i}" for d in ("COM", "LPT") for i in range(1, 10)}
_ENV_SESSION_KEYS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "TERM_SESSION_ID")


def _day_bucket() -> str:
    return "day-" + datetime.now().strftime("%Y%m%d")


def safe_session_id(value) -> str:
    """Map any session id to a filename-safe one.

    [A-Za-z0-9_-]{1,64} is returned unchanged (so the mapping is idempotent);
    anything else becomes 'h-' + sha256(value)[:16]; empty means the day bucket.
    """
    if value is None or str(value) == "":
        return _day_bucket()
    value = str(value)
    if _SAFE_SID.fullmatch(value) and value.upper() not in _RESERVED_SID:
        return value
    import hashlib   # lazy: most ids are already safe (hook startup, P0-5)
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
    return "h-" + digest[:16]


def current_session_id(payload: dict | None = None) -> str:
    """Return a stable, safe id for the current session.

    TOKENME_SESSION wins, then a hook payload's session_id, then host env vars,
    so a whole agent session groups together. Falls back to a per-day bucket
    ('day-YYYYMMDD') — use is_day_bucket() to detect this and optionally warn
    the user that events from the whole day merge.
    """
    candidates = [os.environ.get("TOKENME_SESSION")]
    if isinstance(payload, dict):
        candidates.append(payload.get("session_id"))
    candidates.extend(os.environ.get(k) for k in _ENV_SESSION_KEYS)
    for v in candidates:
        if v:
            return safe_session_id(v)
    return _day_bucket()


def is_day_bucket(sid: str) -> bool:
    """True if the session id is a per-day fallback bucket, not a real session."""
    return sid.startswith("day-")


# ─── locked append / spill ────────────────────────────────────────────────────

LOCK_TIMEOUT = _lock.DEFAULT_TIMEOUT
_BINARY = getattr(os, "O_BINARY", 0)
_SPILL = re.compile(r"(.*)\.spill-\d+-\d+\.jsonl")
_CLAIMED = ".compacting"   # spill file taken by compact_spills(); never read


def _lock_path(jsonl: Path) -> Path:
    return jsonl.with_suffix(".lock")


def _encode_line(event: dict) -> bytes:
    try:
        return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    except UnicodeEncodeError:
        # lone surrogates: \uXXXX escapes keep the line valid UTF-8 JSON
        return (json.dumps(event) + "\n").encode("ascii")


def _write_all(fd: int, data: bytes) -> None:
    # one os.write in practice; loop only guards a short write
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def _append_bytes(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | _BINARY, 0o644)
    try:
        _write_all(fd, data)
    finally:
        os.close(fd)


def _write_spill(path: Path, data: bytes) -> Path:
    """Write *data* to a new spill file next to *path*; never overwrites."""
    stem = path.name[:-len(_SUFFIX)]
    while True:
        spill = path.with_name(f"{stem}.spill-{os.getpid()}-{time.time_ns()}{_SUFFIX}")
        try:
            fd = os.open(str(spill),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY, 0o644)
        except FileExistsError:
            continue
        try:
            _write_all(fd, data)
        finally:
            os.close(fd)
        return spill


def _append_event(path: Path, event: dict) -> None:
    """Append one JSON line under the session lock, or spill it (TM-14)."""
    data = _encode_line(event)
    lock = _lock.FileLock(_lock_path(path), LOCK_TIMEOUT)
    try:
        locked = lock.acquire()
    except OSError:
        locked = False   # lock file unusable: the spill keeps the event
    if not locked:
        _write_spill(path, data)
        return
    try:
        _append_bytes(path, data)
    finally:
        lock.release()


# ─── record ───────────────────────────────────────────────────────────────────

def record(
    kind: str,
    raw_text: str | None = None,
    kept_text: str | None = None,
    raw_tokens: int | None = None,
    kept_tokens: int | None = None,
    layer: int | None = None,
    label: str = "",
    session: str | None = None,
    method: str | None = None,
    metric: str | None = None,
    metadata: dict | None = None,
    status: str | None = None,
) -> dict:
    """Append one event.

    Provide either *_text (counted with estimate.count) or *_tokens (stored as
    'given' — no counting performed). method kwarg overrides the derived label.
    A known raw with an unknown kept is stored as 'unknown_kept' (kept=None,
    saved=None); it never counts as a saving. status may only name a
    TRANSFORM_STATUSES value: raw and kept are then stored as unknown, so a
    pending or unconfirmed rewrite can never add to savings (P3-5).
    """
    if status is not None and status not in TRANSFORM_STATUSES:
        raise ValueError(f"unsupported status: {status}")
    sid = safe_session_id(session) if session else current_session_id()

    derived_method: str = "given"
    if kept_tokens is None and kept_text is not None:
        kept_tokens, derived_method = estimate.count(kept_text)
    if raw_tokens is None and raw_text is not None:
        raw_tokens, m2 = estimate.count(raw_text)
        # propagate worst-case label
        if estimate.is_estimate(m2) or estimate.is_estimate(derived_method):
            derived_method = "~est"
        else:
            derived_method = m2

    final_method = method if method is not None else derived_method
    if status is not None:
        raw_tokens = kept_tokens = saved = None
    elif raw_tokens is not None and kept_tokens is None:
        status, saved = "unknown_kept", None
    elif raw_tokens is None:
        kept_tokens = kept_tokens or 0
        status, saved = "unknown_raw", None
    else:
        status, saved = "measured", raw_tokens - kept_tokens
    final_metric = metric or _default_metric(kind, layer)
    if final_metric not in METRIC_TYPES:
        raise ValueError(f"unsupported metric: {final_metric}")

    event: dict = {
        "ts": time.time(),
        "iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind,
        "layer": layer,
        "raw": raw_tokens,
        "kept": kept_tokens,
        "saved": saved,
        "metric": final_metric,
        "measurement_status": status,
        "method": final_method,
        # secret-shaped text never reaches a session file (P3-3)
        "label": redact.scrub(label)[:200],
    }
    if metadata:
        # Metadata is descriptive telemetry only; it never participates in a
        # token-saving delta.  Keep it JSON-shaped so session files stay
        # portable and auditable.
        event["metadata"] = redact.scrub_obj(dict(metadata))
    _append_event(_session_path(sid), event)
    return event


def record_provider_usage(
    usage: dict,
    label: str = "",
    session: str | None = None,
) -> dict:
    """Store provider usage components without inventing a counterfactual.

    ``raw`` remains unknown: a provider bill is an observation, not evidence
    of what an unoptimized run would have consumed.
    """
    fields = (
        "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
        "fresh_input_tokens", "uncached_input_tokens", "output_tokens",
        "reasoning_output_tokens", "total_tokens", "turns", "malformed_lines",
    )
    metadata = {field: usage.get(field, 0) for field in fields}
    metadata["source"] = usage.get("source", "provider")
    # Keep the evidence labels alongside the observation.  Aggregation still
    # treats the provider total as a kept observation, never as a saving.
    if usage.get("ledger") is not None:
        metadata["ledger"] = usage["ledger"]
    return record(
        kind="provider_usage",
        kept_tokens=int(usage.get("total_tokens", 0) or 0),
        metric="provider_total_tokens",
        method=str(usage.get("source", "provider")),
        label=label,
        session=session,
        metadata=metadata,
    )


# ─── host-usage ledger state (P1-4) ──────────────────────────────────────────
#
# The Stop hook keeps one incremental Claude transcript ledger per session in
# ledger/<sid>.json: byte offsets per transcript file plus per-message.id usage
# (provider.ingest_claude_transcript). It is host-observed usage, kept apart
# from the session events so it is never merged with TokenMe transform deltas.

def ledger_dir(create: bool = True) -> Path:
    d = home() / "ledger"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _ledger_path(sid: str, create: bool = False) -> Path:
    d = ledger_dir(create)
    p = d / (sid + ".json")
    try:
        contained = p.name == sid + ".json" and p.resolve().parent == d.resolve()
    except (OSError, RuntimeError):
        contained = False
    if not contained:
        raise ValueError(f"session id {sid!r} escapes the ledger directory")
    return p


def load_ledger_state(sid: str) -> dict | None:
    """The stored ledger state of session *sid*, or None (missing or corrupt)."""
    try:
        data = _ledger_path(safe_session_id(sid)).read_bytes()   # never creates
        state = json.loads(data.decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or not isinstance(state.get("messages"), dict)             or not isinstance(state.get("files"), dict):
        return None
    return state


def update_ledger_state(sid: str, fn, timeout: float | None = None) -> bool:
    """Run fn(state) -> state under the ledger lock and store the result.

    Written to a temp file and renamed, so a reader never sees half a state.
    Returns False when the lock could not be taken (the next Stop retries).
    """
    sid = safe_session_id(sid)
    path = _ledger_path(sid, create=True)
    lock = _lock.FileLock(path.with_suffix(".lock"),
                          LOCK_TIMEOUT if timeout is None else timeout)
    if not lock.acquire():
        return False
    try:
        state = fn(load_ledger_state(sid))
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY, 0o644)
        try:
            _write_all(fd, json.dumps(state, separators=(",", ":")).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(path))
    finally:
        lock.release()
    return True


def list_ledgers() -> list:
    """[(sid, mtime)] of stored ledger states, newest first."""
    out = []
    d = ledger_dir(create=False)
    if not d.is_dir():
        return []
    for p in d.glob("*.json"):
        try:
            out.append((p.name[:-5], p.stat().st_mtime))
        except OSError:
            continue
    return sorted(out, key=lambda t: -t[1])


# ─── read ─────────────────────────────────────────────────────────────────────

_SUFFIX = ".jsonl"


def _session_path(sid: str) -> Path:
    """Path of a session file; ValueError if it would leave sessions_dir()."""
    d = sessions_dir()
    p = d / (sid + _SUFFIX)
    try:
        contained = (p.name == sid + _SUFFIX
                     and p.resolve().parent == d.resolve())
    except (OSError, RuntimeError):
        contained = False
    if not contained:
        raise ValueError(f"session id {sid!r} escapes the sessions directory")
    return p


class EventList(list):
    """A list of events; .corrupt_lines counts lines skipped while loading."""
    corrupt_lines = 0


def _read_events(p: Path, out: EventList) -> None:
    # bytes + strict per-line decode: one torn or undecodable line costs that
    # line only, never the whole session (TM-15)
    try:
        data = p.read_bytes()
    except FileNotFoundError:
        return
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    for raw in data.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw.decode("utf-8"))
        except ValueError:   # UnicodeDecodeError and JSONDecodeError
            event = None
        if isinstance(event, dict) and _well_typed(event):
            out.append(event)
        else:
            out.corrupt_lines += 1


_NUM = (int, float)
_KEY = (str, int, type(None))   # used as dict keys / set members in aggregate
_PROVIDER_FIELDS = (
    "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
    "fresh_input_tokens", "uncached_input_tokens", "output_tokens",
    "reasoning_output_tokens", "total_tokens", "turns", "malformed_lines",
)


def _num_or_none(v) -> bool:
    return v is None or (isinstance(v, _NUM) and not isinstance(v, bool))


def _well_typed(event: dict) -> bool:
    """True if aggregate() can sum this event; a valid JSON object with wrong
    field types (raw:"abc", kept:[1]) is a corrupt line too (TM-15)."""
    if not (_num_or_none(event.get("raw")) and _num_or_none(event.get("kept"))):
        return False
    if not all(isinstance(event.get(k), _KEY)
               for k in ("layer", "metric", "method", "kind")):
        return False
    metadata = event.get("metadata")
    if metadata is None:
        return True
    if not isinstance(metadata, dict):
        return False
    if event.get("metric") != "provider_total_tokens":
        return True
    # provider usage fields are summed with int(): each must be a number
    for k in _PROVIDER_FIELDS:
        v = metadata.get(k)
        if isinstance(v, str):
            try:
                int(v)
            except ValueError:
                return False
        elif not _num_or_none(v):
            return False
    return True


def spill_files(name: str) -> list[Path]:
    """Spill files of stored session *name*, oldest name first."""
    out = []
    for p in sessions_dir().iterdir():
        m = _SPILL.fullmatch(p.name)
        if m and m.group(1) == name and p.is_file():
            out.append(p)
    return sorted(out, key=lambda p: p.name)


def _has_data(name: str) -> bool:
    return _session_path(name).is_file() or bool(spill_files(name))


def session_files(sid: str) -> list[str]:
    """Stored session names that belong to *sid*.

    A legacy file named exactly *sid* (read-only compatibility), plus the
    safe_session_id(sid) file that new events are written to. A session whose
    events are all still in spill files counts too.
    """
    names: list = []
    for name in (sid, safe_session_id(sid)):
        if name in names:
            continue
        try:
            if _has_data(name):
                names.append(name)
        except ValueError:
            continue
    return names


def _ts_key(event: dict) -> float:
    ts = event.get("ts")
    return float(ts) if isinstance(ts, (int, float)) else 0.0


def load_session(sid: str) -> EventList:
    """Load one stored session; undecodable lines are counted, not fatal.

    *sid* is a name from list_sessions(); for any other value the events of
    its safe_session_id() file are returned. Spill files (lock timeouts) are
    merged in and the result is always ordered by ts, so the same data comes
    back in the same order before and after compact_spills(). Never reads
    outside sessions_dir().
    """
    out = EventList()
    names = session_files(sid)
    if names:
        _read_events(_session_path(names[0]), out)
        for p in spill_files(names[0]):
            _read_events(p, out)
        out.sort(key=_ts_key)   # stable: equal ts keep file order
    return out


def list_sessions() -> list[str]:
    # p.stem would turn a legacy '.jsonl' file into '.jsonl' and lose it
    names = set()
    for p in sessions_dir().glob("*" + _SUFFIX):
        if not p.is_file():
            continue
        m = _SPILL.fullmatch(p.name)
        names.add(m.group(1) if m else p.name[:-len(_SUFFIX)])
    return sorted(names)


def _claimed_files(name: str) -> list[Path]:
    """Spill files of *name* claimed by a compaction that did not finish."""
    out = []
    for p in sessions_dir().iterdir():
        if p.name.endswith(_CLAIMED):
            m = _SPILL.fullmatch(p.name[:-len(_CLAIMED)])
            if m and m.group(1) == name and p.is_file():
                out.append(p)
    return sorted(out, key=lambda p: p.name)


def compact_spills(session: str | None = None,
                   timeout: float | None = None) -> list[dict]:
    """Fold spill files into their main session file, under the session lock.

    Each spill file is first claimed by renaming it to *.compacting, which no
    reader picks up. On Windows the rename fails while another process has the
    file open (a concurrent report); that file is skipped and left for the next
    run, so nothing is ever both appended and still on disk as a spill. The
    claimed lines are then appended in ts order with one write, and the claimed
    files removed. Claimed files left by an interrupted run are folded in on
    the next run. A session whose lock cannot be taken is left as is
    (compacted=False). Returns one dict per session that had spill files.
    """
    names = session_files(session) if session else list_sessions()
    result = []
    for name in names:
        if not (spill_files(name) or _claimed_files(name)):
            continue
        item = {"session": name, "spill_files": len(spill_files(name)),
                "events": 0, "compacted": False}
        main = _session_path(name)
        lock = _lock.FileLock(_lock_path(main), LOCK_TIMEOUT if timeout is None else timeout)
        if not lock.acquire():
            result.append(item)
            continue
        try:
            # under the lock: leftovers from an interrupted run, then claim
            claimed = _claimed_files(name)
            skipped = 0
            for p in spill_files(name):
                target = p.with_name(p.name + _CLAIMED)
                try:
                    os.replace(str(p), str(target))
                except OSError:
                    skipped += 1   # open elsewhere (Windows): next run
                    continue
                claimed.append(target)
            lines = []
            for p in claimed:
                for raw in p.read_bytes().split(b"\n"):
                    if raw.strip():
                        try:
                            ts = _ts_key(json.loads(raw.decode("utf-8")))
                        except (ValueError, AttributeError):
                            ts = float("inf")   # corrupt line: keep it, last
                        lines.append((ts, raw.rstrip(b"\r")))
            lines.sort(key=lambda t: t[0])
            if lines:
                data = b"".join(raw + b"\n" for _, raw in lines)
                try:
                    with main.open("rb") as f:
                        f.seek(-1, os.SEEK_END)
                        if f.read(1) != b"\n":
                            data = b"\n" + data   # never glue onto a torn line
                except OSError:
                    pass   # missing or empty main file
                _append_bytes(main, data)
            for p in claimed:
                # only tokenme's compaction opens *.compacting; if a scanner
                # still holds it, empty it so a later run adds nothing twice
                try:
                    p.unlink()
                except OSError:
                    try:
                        with p.open("wb"):
                            pass
                    except OSError:
                        pass
            item.update(spill_files=len(claimed) + skipped, events=len(lines),
                        compacted=not skipped)
            if skipped:
                item["skipped_files"] = skipped   # still spill files: next run
        finally:
            lock.release()
        result.append(item)
    return result


# ─── purge ────────────────────────────────────────────────────────────────────

def purge(older_than_days: float, session: str | None = None,
          dry_run: bool = False, now: float | None = None) -> list[dict]:
    """Delete session files last written more than *older_than_days* ago.

    Explicit only: nothing in tokenme calls this on its own. Returns one dict
    per matching file (session, path, age_days, bytes, removed); with dry_run
    the files are listed and left in place.
    """
    try:
        days = float(older_than_days)
    except (TypeError, ValueError):
        days = 0.0
    if not days > 0:
        raise ValueError("--older-than must be a positive number of days")
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    names = session_files(session) if session else list_sessions()
    result = []
    for name in names:
        main = _session_path(name)
        for p in [main] + spill_files(name) + _claimed_files(name):
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime >= cutoff:
                continue
            item = {"session": name, "path": str(p),
                    "age_days": round((now - st.st_mtime) / 86400, 1),
                    "bytes": st.st_size, "removed": False}
            if not dry_run:
                # never delete without the lock: a writer may be appending
                lock = _lock.FileLock(_lock_path(main), LOCK_TIMEOUT)
                if lock.acquire():
                    try:
                        # re-check under the lock: a writer may have appended
                        if p.stat().st_mtime < cutoff:
                            p.unlink()
                            item["removed"] = True
                    except OSError:
                        pass
                    finally:
                        lock.release()
                if not item["removed"]:
                    continue
            result.append(item)
    return result


# ─── aggregate ────────────────────────────────────────────────────────────────

def _is_measured(event: dict) -> bool:
    return (event.get("raw") is not None and event.get("kept") is not None
            and event.get("measurement_status") != "unknown_kept")


def _signed_delta(event: dict) -> int | None:
    """Derive the delta from raw/kept so legacy clamped events are corrected."""
    if not _is_measured(event):
        return None
    return int(event["raw"]) - int(event["kept"])


def aggregate(events: list[dict], corrupt_lines: int | None = None) -> dict:
    """Summarise events. corrupt_lines defaults to events.corrupt_lines."""
    if corrupt_lines is None:
        corrupt_lines = getattr(events, "corrupt_lines", 0)
    measured = [e for e in events if _is_measured(e)]
    transforms = transform_counts(events)
    unknown_raw = [e for e in events if e.get("raw") is None
                   and e.get("measurement_status") not in TRANSFORM_STATUSES]
    unknown_kept = [e for e in events
                    if e.get("raw") is not None and not _is_measured(e)]
    kept = sum(e.get("kept") or 0 for e in events)
    raw = sum(e.get("raw") or 0 for e in measured)
    regressions = [e for e in measured if (_signed_delta(e) or 0) < 0]
    coverage = round(100 * len(measured) / len(events), 1) if events else 0.0
    measured_metrics = {
        e.get("metric") or _default_metric(str(e.get("kind") or ""), e.get("layer"))
        for e in measured
    }
    mixed_metrics = len(measured_metrics) > 1
    saved = (sum(_signed_delta(e) or 0 for e in measured)
             if measured and not mixed_metrics else None)
    pct = (round(100 * saved / raw, 1)
           if raw and saved is not None else None)

    by_layer: dict = {}
    by_metric: dict = {}
    provider_usage = {
        "events": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "fresh_input_tokens": 0,
        "uncached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
        "total_tokens": 0,
        "turns": 0,
        "malformed_lines": 0,
    }
    for e in events:
        layer = e.get("layer")
        metric = e.get("metric") or _default_metric(str(e.get("kind") or ""), layer)
        m = by_metric.setdefault(metric, {"net_saved": 0, "raw": 0, "kept": 0,
                                          "events": 0, "measured_events": 0,
                                          "regression_events": 0})
        delta = _signed_delta(e)
        m["net_saved"] += delta or 0
        m["kept"] += e.get("kept") or 0
        m["events"] += 1
        if _is_measured(e):
            m["measured_events"] += 1
            m["raw"] += e.get("raw") or 0
            if (delta or 0) < 0:
                m["regression_events"] += 1
        if metric == "provider_total_tokens":
            provider_usage["events"] += 1
            metadata = e.get("metadata") or {}
            for field in provider_usage:
                if field == "events":
                    continue
                provider_usage[field] += int(metadata.get(field, 0) or 0)
        if layer is None:
            continue
        s = by_layer.setdefault(layer, {"saved": 0, "kept": 0, "events": 0})
        s["saved"] += delta or 0
        s["kept"] += e.get("kept") or 0
        s["events"] += 1

    # method: ~est if any estimate; 'mixed' if several non-estimate kinds
    # (tiktoken / given / provider); else that single method
    methods = {e.get("method") for e in events}
    if any(estimate.is_estimate(m) for m in methods):
        agg_method = "~est"
    elif len(methods) > 1:
        agg_method = "mixed"
    else:
        agg_method = (methods.pop() if methods else "given")

    for metric_summary in by_metric.values():
        metric_raw = metric_summary["raw"]
        metric_summary["net_saved_pct"] = (
            round(100 * metric_summary["net_saved"] / metric_raw, 1)
            if metric_raw else None
        )

    return {
        "events": len(events),
        "unrecognized_shape_events": sum(
            1 for e in events if e.get("kind") == "unrecognized_shape"),
        "failure_events": sum(
            1 for e in events
            if isinstance(e.get("metadata"), dict)
            and e["metadata"].get("status") == "failure_event"),
        "measured_events": len(measured),
        "unknown_raw_events": len(unknown_raw),
        "transform_confirmed_events": transforms["confirmed"],
        "transform_pending_events": transforms["pending"],
        "transform_unconfirmed_events": transforms["unconfirmed"],
        "unknown_kept_events": len(unknown_kept),
        "corrupt_lines": int(corrupt_lines or 0),
        "regression_events": len(regressions),
        "regressed_tokens": -sum(_signed_delta(e) or 0 for e in regressions),
        "coverage_pct": coverage,
        "kept_tokens": kept,
        "raw_tokens_where_known": raw,
        "saved_tokens": saved,
        "saved_pct_where_known": pct,
        "mixed_metrics": mixed_metrics,
        "by_layer": by_layer,
        "by_metric": by_metric,
        "provider_usage": provider_usage if provider_usage["events"] else None,
        "method": agg_method,
    }


# ─── hook transforms and net per session (P3-5, P3-6) ────────────────────────

def _transform_id(event: dict):
    md = event.get("metadata")
    tid = md.get("transform_id") if isinstance(md, dict) else None
    return tid if isinstance(tid, str) and tid else None


def transform_counts(events: list[dict]) -> dict:
    """Hook rewrites by state: confirmed (a 'measured' resolution), unconfirmed,
    and pending (recorded, never resolved: no PostToolBatch reached us)."""
    pending, resolved = set(), {}
    for e in events:
        tid = _transform_id(e)
        if tid is None:
            continue
        status = e.get("measurement_status")
        if status == TRANSFORM_PENDING:
            pending.add(tid)
        elif status in ("measured", TRANSFORM_UNCONFIRMED):
            resolved[tid] = status
    return {"confirmed": sum(1 for s in resolved.values() if s == "measured"),
            "unconfirmed": sum(1 for s in resolved.values() if s != "measured"),
            "pending": len(pending - set(resolved))}


def host_capped(text: str, event: str = hostcaps.SUCCESS_EVENT) -> tuple[str, str]:
    """(what the host shows without TokenMe, counterfactual label) (P3-6).

    Success: an output above INLINE_CAP_CHARS is seen as its PREVIEW_CHARS
    preview. Failure: a FAILURE_EXCERPT_CHARS head-and-tail excerpt. A
    saving is computed against this text, never against the full raw.
    """
    text = text or ""
    if event == hostcaps.FAILURE_EVENT:
        cap = hostcaps.FAILURE_EXCERPT_CHARS
        if len(text) <= cap:
            return text, "raw"
        return text[:cap // 2] + text[-(cap // 2):], "host_capped"
    if len(text) <= hostcaps.INLINE_CAP_CHARS:
        return text, "raw"
    return text[:hostcaps.PREVIEW_CHARS], "host_capped"


def transform_measure(raw_text: str, kept_text: str, event: str = hostcaps.SUCCESS_EVENT,
                      counter=None) -> dict:
    """Counterfactual-based numbers of one rewrite: raw is the host-capped
    counterfactual, kept the rewrite. counter: text -> (tokens, method)."""
    count = counter or (lambda t: estimate.count(t, force_heuristic=True))
    cf, label = host_capped(raw_text, event)
    raw_tok, method = count(cf)
    kept_tok = count(kept_text)[0]
    return {"raw": raw_tok, "kept": kept_tok, "saved": raw_tok - kept_tok,
            "counterfactual": label, "counterfactual_chars": len(cf), "method": method}


NET_LABEL = ("inferred model-visible delta (o200k proxy), not a cost saving")


def net_session(events: list[dict], ledger_state: dict | None = None) -> dict:
    """Net per session (P3-6): confirmed savings minus every overhead.

    confirmed_savings  measured hook rewrites, gross of their markers
    marker_overhead    marker and footer tokens those rewrites added
    recall_cost        `tokenme recall` output that re-entered context
    policy_overhead    injected policy tokens x the provider requests that
                       carried them (P1-4 ledger); 'unknown', never 0, when
                       a policy was injected and no ledger exists
    All of it is an inferred delta in tokens, never a cost: only provider
    cost is labelled cost, and nothing here is added to provider totals.
    """
    confirmed = marker = recall_cost = 0
    n_confirmed = n_recalls = 0
    for e in events:
        md = e.get("metadata") if isinstance(e.get("metadata"), dict) else {}
        if _transform_id(e) and _is_measured(e):
            mk = md.get("marker_tokens")
            mk = int(mk) if isinstance(mk, int) and not isinstance(mk, bool) else 0
            confirmed += (_signed_delta(e) or 0) + mk
            marker += mk
            n_confirmed += 1
        elif md.get("recall_of") and e.get("kind") == "tool_call":
            recall_cost += int(e.get("kept") or 0)
            n_recalls += 1
    injections = [e for e in events if e.get("kind") == "policy_injection"]
    policy: dict = {"tokens": 0, "method": "no_injection", "requests": None}
    if injections:
        main = max((int(e.get("kept") or 0) for e in injections
                    if (e.get("metadata") or {}).get("event") != "SubagentStart"), default=0)
        sub = max((int(e.get("kept") or 0) for e in injections
                   if (e.get("metadata") or {}).get("event") == "SubagentStart"), default=0)
        if ledger_state is None:
            policy = {"tokens": None, "method": "unknown", "requests": None,
                      "per_request": main or sub}
        else:
            from . import provider
            req = provider.claude_request_counts(ledger_state)
            policy = {"tokens": main * req["main"] + sub * req["sidechain"],
                      "method": "provider", "requests": req, "per_request": main or sub}
    overheads = marker + recall_cost + (policy["tokens"] or 0)
    complete = policy["tokens"] is not None
    return {
        "confirmed_savings": confirmed,
        "confirmed_transforms": n_confirmed,
        "marker_overhead": marker,
        "recall_cost": recall_cost,
        "recall_events": n_recalls,
        "policy_overhead": policy,
        "net": confirmed - overheads,
        "complete": complete,
        "label": NET_LABEL if complete else
                 NET_LABEL + "; incomplete: policy overhead unknown (no ledger)",
        "method": "~est",
        "transforms": transform_counts(events),
    }
