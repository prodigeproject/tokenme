"""Mechanical session facts for the compaction checkpoint (P3-7).

facts(transcript_path, events, cwd) reads a Claude Code transcript (JSONL)
and this session's TokenMe events, and returns plain facts:

  request    the first user request (truncated to REQUEST_MAX_TOKENS)
  edited     files changed by Edit/Write/MultiEdit/NotebookEdit, most
             recent first
  read       the READ_RECENT most recently read files (Read), most recent
             first
  failing    the last FAILING_MAX Bash calls whose tool_result had
             is_error, with the exit code and up to 3 error lines
  todos      the state of the last TodoWrite call
  recall_ids recall ids of compressed results (from the TokenMe events)

Nothing is summarised or inferred: every value is copied from a tool_use
input, a tool_result or a user message, cut to one line, and scrubbed with
tokenme.redact. Sidechain (subagent) entries are skipped. The transcript is
only read; it is never written (THREAT_MODEL.md).

Stdlib only, import-light: the pre-compact hook imports this.
"""
from __future__ import annotations

import json
import os
import re
import time

REQUEST_MAX_TOKENS = 300
READ_RECENT = 10
FAILING_MAX = 3
ERROR_LINES_MAX = 3
EDITED_MAX = 500          # stored; the total is kept so omissions are stated
TODOS_MAX = 50
RECALL_MAX = 20
ITEM_CHARS = 200          # one command, error line, todo or path
READ_CAP = 128 * 1024 * 1024
DEADLINE_S = 3.0

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

# A user entry that is not a typed request: slash-command echoes, local
# command output, hook/system reminders and compaction summaries.
_NOT_REQUEST = re.compile(r"^\s*<(?:command-|local-command-|system-reminder|"
                          r"user-prompt-submit-hook|bash-)")
_ERROR_LINE = re.compile(
    r"(?i)\b(?:error|errors|failed|failure|fail|exception|traceback|fatal|"
    r"panic|denied|cannot|can't|not found|no such file|assert\w*|undefined|"
    r"refused|timed out|invalid)\b")
_EXIT_LINE = re.compile(r"^\s*Exit code (-?\d+)\s*$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Marker words of TokenMe's own injected text: a quoted copy inside a fact
# must not read as a second checkpoint or policy block.
_MARKERS = re.compile(r"TOKENME (CHECKPOINT|POLICY)")


def one_line(text, limit: int = ITEM_CHARS) -> str:
    """*text* as one stripped line of at most *limit* chars, secrets scrubbed."""
    from . import redact
    if not isinstance(text, str):
        return ""
    s = _CONTROL.sub(" ", text.replace("\r", " ").replace("\n", " "))
    s = " ".join(s.split())
    s = redact.scrub(s)
    s = _MARKERS.sub(lambda m: "TOKENME-" + m.group(1), s)
    if len(s) > limit:
        s = s[:limit - 3].rstrip() + "..."
    return s


def _relpath(path: str, cwd) -> str:
    if not isinstance(cwd, str) or not cwd:
        return path
    base = cwd.rstrip("/\\")
    for sep in ("/", "\\"):
        prefix = base + sep
        if os.path.normcase(path[:len(prefix)]) == os.path.normcase(prefix):
            return path[len(prefix):] or path
    return path


def _text_of(content) -> str:
    """Text of a message content (a string, or a list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict) and b.get("type") == "text" \
                    and isinstance(b.get("text"), str):
                parts.append(b["text"])
        return "\n".join(parts)
    return ""


def _is_request(entry: dict, msg: dict) -> bool:
    if entry.get("isMeta") or entry.get("isCompactSummary") \
            or entry.get("isVisibleInTranscriptOnly"):
        return False
    content = msg.get("content")
    if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return False
    text = _text_of(content)
    return bool(text.strip()) and not _NOT_REQUEST.match(text)


def upper_tokens(text: str) -> int:
    """A conservative o200k_base count of *text* without a tokenizer.

    1.3x the calibrated estimate, and at least one token per 3 chars. It is
    still an estimate ('~est'): tests/test_continuity.py checks it against
    the real encoder when tiktoken and its cached BPE are installed.
    """
    if not text:
        return 0
    from . import estimate
    est = estimate.heuristic_tokens_calibrated(text)
    return max(int(est * 1.3) + 1, (len(text) + 2) // 3)


def truncate_tokens(text: str, max_tokens: int):
    """(text, truncated) with upper_tokens(text) <= max_tokens."""
    if upper_tokens(text) <= max_tokens:
        return text, False
    lo, hi = 0, len(text)
    while lo < hi:                      # longest prefix that fits with '...'
        mid = (lo + hi + 1) // 2
        if upper_tokens(text[:mid].rstrip() + "...") <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "...", True


def _error_lines(text: str):
    """(exit code or None, up to ERROR_LINES_MAX error lines) of a failed result."""
    code = None
    lines = []
    for ln in text.splitlines():
        m = _EXIT_LINE.match(ln)
        if m and code is None:
            code = int(m.group(1))
            continue
        if ln.strip():
            lines.append(ln)
    hits = [ln for ln in lines if _ERROR_LINE.search(ln)]
    pick = hits[-ERROR_LINES_MAX:] if hits else lines[-1:]
    return code, [one_line(ln) for ln in pick if one_line(ln)]


def _iter_entries(path: str, deadline: float, cap: int):
    """Yield (entry, partial-flag holder) for lines that may carry a fact.

    Only lines holding a user message, a tool_use or a tool_result are
    parsed. Stops at *cap* bytes or the *deadline* (time.monotonic()).
    """
    state = {"partial": False}
    read = 0
    try:
        f = open(path, "rb")
    except OSError:
        return state, iter(())

    def gen():
        nonlocal read
        with f:
            for raw in f:
                read += len(raw)
                if read > cap or time.monotonic() > deadline:
                    state["partial"] = True
                    return
                if (b'"tool_use"' not in raw and b'"tool_result"' not in raw
                        and b'"user"' not in raw):
                    continue
                try:
                    entry = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    yield entry
    return state, gen()


def facts(transcript_path, events=None, cwd=None, deadline_s: float = DEADLINE_S,
          cap: int = READ_CAP) -> dict:
    """The checkpoint facts of one session (see the module docstring).

    *events* are the session's TokenMe events (tracker.load_session); only
    recall ids are taken from them. A missing or unreadable transcript gives
    empty facts. 'partial' is True when the read stopped at the byte cap or
    the deadline.
    """
    out = {"request": "", "request_truncated": False, "edited": [],
           "edited_total": 0, "read": [], "read_total": 0, "failing": [],
           "failing_total": 0, "todos": [], "todos_total": 0,
           "recall_ids": [], "partial": False}
    edited: dict = {}       # path -> order of the last edit
    read: dict = {}
    bash: dict = {}         # tool_use id -> command
    failing: list = []
    todos = None
    n = 0
    if isinstance(transcript_path, str) and os.path.isfile(transcript_path):
        state, entries = _iter_entries(transcript_path,
                                       time.monotonic() + deadline_s, cap)
        for entry in entries:
            if entry.get("isSidechain"):
                continue
            msg = entry.get("message")
            if not isinstance(msg, dict):
                continue
            if cwd is None and isinstance(entry.get("cwd"), str):
                cwd = entry["cwd"]
            content = msg.get("content")
            if entry.get("type") == "user":
                if not out["request"] and _is_request(entry, msg):
                    text = _CONTROL.sub(" ", _text_of(content)).strip()
                    from . import redact
                    out["request"], out["request_truncated"] = truncate_tokens(
                        _MARKERS.sub(lambda m: "TOKENME-" + m.group(1),
                                     redact.scrub(text)), REQUEST_MAX_TOKENS)
                if isinstance(content, list):
                    for b in content:
                        if not (isinstance(b, dict) and b.get("type") == "tool_result"
                                and b.get("is_error") is True):
                            continue
                        cmd = bash.get(b.get("tool_use_id"))
                        if cmd is None:
                            continue
                        code, errs = _error_lines(_text_of(b.get("content")))
                        failing.append({"command": one_line(cmd), "exit": code,
                                        "errors": errs})
                continue
            if entry.get("type") != "assistant" or not isinstance(content, list):
                continue
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                    continue
                name, inp = b.get("name"), b.get("input")
                if not isinstance(inp, dict):
                    continue
                n += 1
                if name in EDIT_TOOLS:
                    p = inp.get("file_path") or inp.get("notebook_path")
                    if isinstance(p, str) and p:
                        edited.pop(p, None)
                        edited[p] = n
                elif name == "Read":
                    p = inp.get("file_path")
                    if isinstance(p, str) and p:
                        read.pop(p, None)
                        read[p] = n
                elif name == "Bash":
                    if isinstance(b.get("id"), str) and isinstance(inp.get("command"), str):
                        bash[b["id"]] = inp["command"]
                elif name == "TodoWrite" and isinstance(inp.get("todos"), list):
                    todos = inp["todos"]
        out["partial"] = state["partial"]

    def paths(d: dict, limit: int) -> list:
        ordered = sorted(d, key=d.get, reverse=True)[:limit]
        return [one_line(_relpath(p, cwd)) for p in ordered]

    out["edited"], out["edited_total"] = paths(edited, EDITED_MAX), len(edited)
    out["read"], out["read_total"] = paths(read, READ_RECENT), len(read)
    out["failing"], out["failing_total"] = failing[-FAILING_MAX:], len(failing)
    if todos is not None:
        items = []
        for t in todos:
            if isinstance(t, dict) and isinstance(t.get("content"), str):
                status = t.get("status") if isinstance(t.get("status"), str) else "?"
                items.append({"status": one_line(status, 20),
                              "content": one_line(t["content"])})
        out["todos"], out["todos_total"] = items[:TODOS_MAX], len(items)
    out["recall_ids"] = recall_ids(events or ())
    return out


def recall_ids(events) -> list:
    """Recall ids in *events*, most recent first (rewrites and recalls)."""
    from .compress import recall
    seen: list = []
    for e in reversed(list(events)):
        md = e.get("metadata") if isinstance(e, dict) else None
        if not isinstance(md, dict):
            continue
        for key in ("recall_id", "recall_of"):
            rid = md.get(key)
            if isinstance(rid, str) and recall.valid_id(rid) and rid not in seen:
                seen.append(rid)
        if len(seen) >= RECALL_MAX:
            break
    return seen[:RECALL_MAX]
