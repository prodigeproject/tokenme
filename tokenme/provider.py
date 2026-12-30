"""Provider usage and tokenizer adapter contracts.

The parser keeps raw provider counters, local estimates, and unavailable
fields separate.  A flat compatibility dictionary is still returned by
``parse_codex_jsonl`` for existing hosts and benchmark scripts.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from . import _io, estimate


USAGE_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


@dataclass(frozen=True)
class TokenCount:
    """A count with evidence and scope labels."""

    value: int
    method: str
    confidence: str
    scope: str
    provider: str | None = None
    model: str | None = None
    known: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


class TokenizerAdapter(Protocol):
    """Provider/model tokenizer hook supplied by a host integration."""

    provider: str

    def count(self, text: str, model: str | None = None) -> TokenCount:
        ...


_TOKENIZER_ADAPTERS: dict[str, TokenizerAdapter] = {}


def register_tokenizer_adapter(adapter: TokenizerAdapter) -> None:
    """Register or replace an adapter for one provider in this process."""
    name = str(getattr(adapter, "provider", "")).strip().lower()
    if not name:
        raise ValueError("tokenizer adapter needs a provider name")
    _TOKENIZER_ADAPTERS[name] = adapter


def clear_tokenizer_adapters() -> None:
    _TOKENIZER_ADAPTERS.clear()


def count_text(
    text: str | None,
    *,
    provider: str | None = None,
    model: str | None = None,
    force_heuristic: bool = False,
    scope: str = "visible_text",
) -> TokenCount:
    """Count text through a host adapter or a clearly labelled fallback.

    Public local tokenizers are ``known=False`` unless a provider adapter
    explicitly vouches for them; hidden system/tool framing remains outside
    the count's scope.
    """
    name = (provider or "").strip().lower()
    adapter = _TOKENIZER_ADAPTERS.get(name) if name else None
    if adapter is not None:
        result = adapter.count(text or "", model=model)
        if not isinstance(result, TokenCount):
            raise TypeError("tokenizer adapter must return TokenCount")
        return result
    value, method = estimate.count_for_model(
        text, model=model, force_heuristic=force_heuristic)
    return TokenCount(
        value=value,
        method=method,
        confidence="low" if method == "~est" else "medium",
        scope=scope,
        provider=provider,
        model=model,
        known=False,
    )


def _nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def parse_codex_jsonl_ledger(
    text: str | bytes,
    *,
    provider: str = "openai",
    model: str | None = None,
) -> dict:
    """Parse Codex JSONL and attach a raw/inferred/unknown evidence ledger.

    ``total_tokens`` is always ``input_tokens + output_tokens``.  Reasoning is
    a component of output and is never added again.  Missing component fields
    are listed as unknown rather than silently represented as measured zero.

    ``text`` may be raw bytes (UTF-8, or UTF-16 with a BOM as written by
    PowerShell 5.1 ``>``); they are decoded like ``_io.read_input``.  A
    stray U+FEFF at the start of a line is ignored.  A non-empty input that
    yields zero turns adds a "no turns parsed" entry to ``ledger.warnings``.
    """
    if isinstance(text, (bytes, bytearray)):
        text = _io.decode_bytes(bytes(text))[0]
    totals = {field: 0 for field in USAGE_FIELDS}
    turns = malformed_lines = 0
    unknown: set[str] = set()
    invalid: set[str] = set()
    flags: set[str] = set()
    for line in text.splitlines():
        line = line.lstrip("\ufeff")
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            malformed_lines += 1
            continue
        if not isinstance(event, dict) or event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            unknown.update(USAGE_FIELDS)
            continue
        turns += 1
        for field in USAGE_FIELDS:
            raw = usage.get(field)
            if field == "cache_write_input_tokens" and raw in (None, 0):
                alt = usage.get("cache_creation_input_tokens")
                if alt is not None:
                    raw = alt
            value = _nonnegative_int(raw)
            if value is None:
                unknown.add(field)
                if raw is not None:
                    invalid.add(field)
                continue
            totals[field] += value

        # consistency (TM-28): cached input is a component of input and
        # reasoning a component of output; a turn that says otherwise is
        # reported, never silently clamped
        ci, inp = _nonnegative_int(usage.get("cached_input_tokens")), \
            _nonnegative_int(usage.get("input_tokens"))
        if ci is not None and inp is not None and ci > inp:
            flags.add("cached_input_tokens > input_tokens")
        ro, out = _nonnegative_int(usage.get("reasoning_output_tokens")), \
            _nonnegative_int(usage.get("output_tokens"))
        if ro is not None and out is not None and ro > out:
            flags.add("reasoning_output_tokens > output_tokens")

    if turns == 0:
        unknown.update(USAGE_FIELDS)
    totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    totals["uncached_input_tokens"] = max(
        0, totals["input_tokens"] - totals["cached_input_tokens"])
    totals["fresh_input_tokens"] = (
        totals["uncached_input_tokens"] + totals["cache_write_input_tokens"]
    )
    totals["turns"] = turns
    totals["malformed_lines"] = malformed_lines
    totals["source"] = "provider:codex-jsonl"
    basis = "raw_provider" if turns and not unknown and not invalid else (
        "partial" if turns else "unknown"
    )
    warnings: list[str] = []
    if turns == 0 and text.strip():
        warnings.append(
            "no turns parsed from non-empty input "
            f"({malformed_lines} malformed line(s)); expected Codex JSONL "
            "with 'turn.completed' events")
    totals["ledger"] = {
        "basis": basis,
        "provider": provider,
        "model": model,
        "raw": {field: totals[field] for field in USAGE_FIELDS},
        "inferred": {},
        "unknown": sorted(unknown),
        "invalid": sorted(invalid),
        "malformed_lines": malformed_lines,
        "warnings": warnings,
        "consistency": "inconsistent" if flags else "ok",
        "flags": sorted(flags),
        "parser_version": CODEX_PARSER_VERSION,
    }
    return totals


CODEX_PARSER_VERSION = 2


def parse_codex_jsonl(text: str) -> dict:
    """Compatibility wrapper for :func:`parse_codex_jsonl_ledger`."""
    return parse_codex_jsonl_ledger(text)


def codex_hook_usage(token_usage, *, model: str | None = None) -> dict | None:
    """Usage of one Codex PostModelRequest hook payload's token_usage, or None.

    Shaped like one turn of parse_codex_jsonl_ledger, source
    'provider:codex-hook'. Record-only: it is an observation of what the
    provider billed, never a counterfactual.
    """
    if not isinstance(token_usage, dict):
        return None
    line = json.dumps({"type": "turn.completed", "usage": token_usage})
    usage = parse_codex_jsonl_ledger(line, model=model)
    usage["source"] = "provider:codex-hook"
    return usage


def detect_format(text: str | bytes) -> str:
    """'codex-jsonl', 'claude-jsonl' or 'unknown' from the first parseable lines."""
    if isinstance(text, (bytes, bytearray)):
        text = _io.decode_bytes(bytes(text))[0]
    seen = 0
    for line in text.splitlines():
        line = line.lstrip("﻿").strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if isinstance(kind, str) and (kind.startswith(("turn.", "thread.", "item."))):
            return "codex-jsonl"
        if isinstance(event.get("message"), dict) or "sessionId" in event \
                or "isSidechain" in event:
            return "claude-jsonl"
        seen += 1
        if seen >= 200:
            break
    return "unknown"


# ── Claude Code transcripts (P1-4, TM-28) ───────────────────────────────────
#
# A Claude Code transcript (~/.claude/projects/<project>/<session>.jsonl, and
# <session>/subagents/agent-*.jsonl for subagents) has one JSON object per
# line. Assistant lines carry message.id, message.model and message.usage.
# One API response is streamed as several lines (one per content block) that
# share message.id; their usage repeats, except output_tokens, which grows to
# its final value. So each message.id is counted once, with the per-field
# maximum over its lines (idempotent: re-reading a line never double counts).
# Anthropic's input_tokens excludes cache reads and writes; the split of cache
# writes into 5-minute and 1-hour TTLs is usage.cache_creation.ephemeral_*.

CLAUDE_PARSER_VERSION = 1
CLAUDE_FIELDS = (
    "input_tokens",                       # uncached input
    "cache_creation_5m_input_tokens",
    "cache_creation_1h_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)
_CLAUDE_EXTRA = ("thinking_tokens",)      # output_tokens_details; part of output
_CLAUDE_USAGE_KEYS = frozenset({
    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
    "output_tokens", "cache_creation", "service_tier", "server_tool_use",
    "output_tokens_details", "inference_geo", "speed", "iterations",
    "fallback_credit"})
_SAFE_NAME = None          # compiled lazily (re is not needed on most paths)
_MAX_NAMES = 32


def _safe_name(name) -> bool:
    global _SAFE_NAME
    if _SAFE_NAME is None:
        import re
        _SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,63}")
    return isinstance(name, str) and bool(_SAFE_NAME.fullmatch(name))


def new_claude_state() -> dict:
    """Empty incremental state for ingest_claude_bytes / ingest_claude_transcript."""
    return {"parser_version": CLAUDE_PARSER_VERSION, "messages": {}, "files": {},
            "unknown_usage_keys": [], "source_id": None}


def _file_state(state: dict, name: str) -> dict:
    return state["files"].setdefault(name, {
        "offset": 0, "lines": 0, "entries": 0, "malformed_lines": 0,
        "truncated_final_line": False})


def _usage_vector(usage: dict, unknown_keys: list):
    """([5 fields + thinking], missing fields, flags) of one message.usage."""
    vec, missing, flags = [0] * (len(CLAUDE_FIELDS) + 1), [], []
    for k in usage:
        if k not in _CLAUDE_USAGE_KEYS and _safe_name(k) and k not in unknown_keys \
                and len(unknown_keys) < _MAX_NAMES:
            unknown_keys.append(k)
    for i, key in ((0, "input_tokens"), (3, "cache_read_input_tokens"),
                   (4, "output_tokens")):
        v = _nonnegative_int(usage.get(key))
        if v is None:
            missing.append(CLAUDE_FIELDS[i])
        else:
            vec[i] = v
    total_write = _nonnegative_int(usage.get("cache_creation_input_tokens"))
    split = usage.get("cache_creation")
    w5 = w1 = None
    if isinstance(split, dict):
        w5 = _nonnegative_int(split.get("ephemeral_5m_input_tokens"))
        w1 = _nonnegative_int(split.get("ephemeral_1h_input_tokens"))
    if w5 is not None and w1 is not None:
        vec[1], vec[2] = w5, w1
        if total_write is not None and w5 + w1 != total_write:
            flags.append("cache_creation split != cache_creation_input_tokens")
    elif total_write is not None:
        # older transcripts: no TTL split. Counted as 5m and flagged.
        vec[1] = total_write
        if total_write:
            flags.append("cache_creation TTL split unknown (counted as 5m)")
    else:
        missing.extend(CLAUDE_FIELDS[1:3])
    details = usage.get("output_tokens_details")
    think = _nonnegative_int(details.get("thinking_tokens")) \
        if isinstance(details, dict) else None
    if think is None:
        missing.append("thinking_tokens")
    else:
        vec[5] = think
        if think > vec[4]:
            flags.append("thinking_tokens > output_tokens")
    return vec, missing, flags


def _ingest_line(state: dict, fs: dict, raw: bytes, *, is_subagent_file: bool) -> None:
    fs["lines"] += 1
    # cheap prefilter: only assistant lines carry usage; tool output lines can
    # be megabytes and are never parsed
    if b'"usage"' not in raw:
        return
    try:
        entry = json.loads(raw.decode("utf-8"))
    except ValueError:            # JSONDecodeError and UnicodeDecodeError
        fs["malformed_lines"] += 1
        return
    if not isinstance(entry, dict):
        return
    msg = entry.get("message")
    if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
        return
    if entry.get("type") not in (None, "assistant") or msg.get("role") not in (None, "assistant"):
        return
    fs["entries"] += 1
    key = msg.get("id") or entry.get("requestId") or entry.get("uuid")
    if not isinstance(key, str) or not key:
        import hashlib
        key = "line:" + hashlib.sha256(raw).hexdigest()[:24]
    vec, missing, flags = _usage_vector(msg["usage"], state["unknown_usage_keys"])
    model = msg.get("model")
    model = model if isinstance(model, str) and model else "unknown"
    sidechain = bool(entry.get("isSidechain")) or is_subagent_file
    rec = state["messages"].get(key)
    if rec is None:
        state["messages"][key] = {"m": model[:80], "sc": int(sidechain), "u": vec,
                                  "miss": sorted(set(missing)), "f": flags, "n": 1}
        return
    rec["n"] += 1
    rec["u"] = [max(a, b) for a, b in zip(rec["u"], vec)]
    # a field is missing only if no line of the message carried it
    rec["miss"] = sorted(set(rec["miss"]) & set(missing))
    rec["f"] = sorted(set(rec["f"]) | set(flags))
    rec["sc"] = int(rec["sc"] or sidechain)


def ingest_claude_bytes(state: dict, data: bytes, name: str = "main", *,
                        final: bool = True, is_subagent_file: bool = False) -> int:
    """Ingest transcript bytes into *state*; returns the bytes consumed.

    With final=False an unterminated last line is left unconsumed (the host
    may still be writing it); with final=True it is parsed, and when it is
    not valid JSON it is ledgered as truncated_final_line, never fatal.
    """
    fs = _file_state(state, name)
    if fs["offset"] == 0 and data.startswith(b"\xef\xbb\xbf"):
        start = 3
    else:
        start = 0
    end = len(data)
    if not final:
        nl = data.rfind(b"\n")
        end = nl + 1 if nl >= 0 else 0
    body = data[start:end]
    lines = body.split(b"\n")
    tail_complete = body.endswith(b"\n") or not body
    for i, raw in enumerate(lines):
        raw = raw.strip()
        if not raw:
            continue
        last = i == len(lines) - 1 and not tail_complete
        before = fs["malformed_lines"]
        _ingest_line(state, fs, raw, is_subagent_file=is_subagent_file)
        if last and fs["malformed_lines"] > before:
            fs["malformed_lines"] = before
            fs["truncated_final_line"] = True
    fs["offset"] += end
    return end


def _empty_fields() -> dict:
    d = {f: 0 for f in CLAUDE_FIELDS}
    d["thinking_tokens"] = 0
    d["messages"] = 0
    return d


def _add(dst: dict, vec) -> None:
    for i, f in enumerate(CLAUDE_FIELDS):
        dst[f] += vec[i]
    dst["thinking_tokens"] += vec[5]
    dst["messages"] += 1


def _finish(d: dict) -> dict:
    d["cache_creation_input_tokens"] = (d["cache_creation_5m_input_tokens"]
                                        + d["cache_creation_1h_input_tokens"])
    d["total_input_tokens"] = (d["input_tokens"] + d["cache_creation_input_tokens"]
                               + d["cache_read_input_tokens"])
    d["total_tokens"] = d["total_input_tokens"] + d["output_tokens"]
    return d


def _merged_sources(state: dict):
    """(messages, file states, unknown keys, source count) over every transcript
    folded into *state*; a message.id seen in two transcripts counts once."""
    others = state.get("others")
    subs = [state] + [o for o in (others.values() if isinstance(others, dict) else ())
                      if isinstance(o, dict)]
    if len(subs) == 1:
        return (state["messages"], list(state["files"].values()),
                state["unknown_usage_keys"], 1)
    messages: dict = {}
    files: list = []
    unknown: set = set()
    for s in subs:
        files.extend(v for v in (s.get("files") or {}).values() if isinstance(v, dict))
        unknown.update(s.get("unknown_usage_keys") or ())
        for key, rec in (s.get("messages") or {}).items():
            cur = messages.get(key)
            if cur is None:
                messages[key] = dict(rec)
                continue
            cur["n"] += rec["n"]
            cur["u"] = [max(a, b) for a, b in zip(cur["u"], rec["u"])]
            cur["miss"] = sorted(set(cur["miss"]) & set(rec["miss"]))
            cur["f"] = sorted(set(cur["f"]) | set(rec["f"]))
            cur["sc"] = int(cur["sc"] or rec["sc"])
    return messages, files, sorted(unknown), len(subs)


def claude_request_counts(state: dict) -> dict:
    """Provider requests (distinct message ids) in *state*: main thread and
    sidechain (subagent). Used for the policy overhead of P3-6."""
    messages = _merged_sources(state)[0]
    side = sum(1 for rec in messages.values() if rec.get("sc"))
    return {"main": len(messages) - side, "sidechain": side}


def claude_ledger_from_state(state: dict) -> dict:
    """Totals of an ingested Claude transcript state (see parse_claude_transcript_ledger)."""
    totals, main, sub = _empty_fields(), _empty_fields(), _empty_fields()
    by_model: dict = {}
    missing: set = set()
    flags: set = set()
    entries = 0
    messages, files, unknown_keys, n_sources = _merged_sources(state)
    for rec in messages.values():
        vec = rec["u"]
        _add(totals, vec)
        _add(sub if rec["sc"] else main, vec)
        _add(by_model.setdefault(rec["m"], _empty_fields()), vec)
        missing.update(rec["miss"])
        flags.update(rec["f"])
        entries += rec["n"]
    malformed = sum(f["malformed_lines"] for f in files)
    truncated = any(f["truncated_final_line"] for f in files)
    lines = sum(f["lines"] for f in files)
    oversized = sum(f.get("oversized_lines", 0) for f in files)
    n = len(messages)
    # thinking_tokens is a diagnostic; a transcript without it is still raw
    hard_missing = sorted(m for m in missing if m != "thinking_tokens")
    basis = "unknown" if not n else ("partial" if hard_missing else "raw_provider")
    warnings = []
    if not n and lines:
        warnings.append(f"no assistant usage parsed from {lines} non-empty line(s) "
                        f"({malformed} malformed); expected a Claude Code transcript")
    if truncated:
        warnings.append("truncated final line ledgered, not counted")
    if oversized:
        warnings.append(f"{oversized} line(s) longer than the ingest cap skipped, "
                        "not counted")
    if n_sources > 1:
        warnings.append(f"{n_sources} transcripts share this session id; "
                        "their usage is combined (each message.id once)")
    if state.get("dropped_sources"):
        warnings.append(f"{state['dropped_sources']} older transcript(s) dropped "
                        "from this ledger (source limit)")
    consistency_flags = sorted(f for f in flags if "!=" in f or ">" in f)
    out = dict(_finish(totals))     # a copy: totals keeps Anthropic's meaning
    # flat fields in the codex-compatible vocabulary, for record_provider_usage
    out.update({
        "cached_input_tokens": totals["cache_read_input_tokens"],
        "cache_write_input_tokens": totals["cache_creation_input_tokens"],
        "uncached_input_tokens": totals["input_tokens"],
        "fresh_input_tokens": totals["input_tokens"] + totals["cache_creation_input_tokens"],
        "reasoning_output_tokens": totals["thinking_tokens"],
        "turns": n,
        "malformed_lines": malformed,
    })
    # Anthropic input_tokens is the uncached part; the shared vocabulary's
    # input_tokens is all input (codex convention)
    out["anthropic_input_tokens"] = totals["input_tokens"]
    out["input_tokens"] = totals["total_input_tokens"]
    return {
        **out,
        "source": "provider:claude-transcript",
        "parser_version": CLAUDE_PARSER_VERSION,
        "messages": n,
        "entries": entries,
        "duplicate_entries": entries - n,
        "lines": lines,
        "truncated_final_line": truncated,
        "totals": {k: totals[k] for k in CLAUDE_FIELDS + ("thinking_tokens",
                   "cache_creation_input_tokens", "total_input_tokens", "total_tokens")},
        "main": _finish(main),
        "subagent": _finish(sub),
        "by_model": {m: _finish(v) for m, v in sorted(by_model.items())},
        "ledger": {
            "basis": basis,
            "provider": "anthropic",
            "unknown": hard_missing if n else list(CLAUDE_FIELDS),
            "unknown_usage_keys": sorted(unknown_keys),
            "malformed_lines": malformed,
            "oversized_lines": oversized,
            "sources": n_sources,
            "warnings": warnings,
            "consistency": "inconsistent" if consistency_flags else "ok",
            "flags": sorted(flags),
            "parser_version": CLAUDE_PARSER_VERSION,
        },
    }


def parse_claude_transcript_ledger(text, *, subagent_files=()) -> dict:
    """Parse one whole Claude Code transcript (str or bytes) into a ledger.

    Each message.id is counted once; input, 5m and 1h cache writes, cache
    reads and output are totalled per model, and sidechain (subagent)
    messages are split out under 'subagent'. Malformed lines are counted in
    the ledger, a truncated final line is ledgered, and an input with no
    usage is basis 'unknown' with a warning, never a measured zero. Bytes may
    be UTF-8 (with or without BOM) or UTF-16 with a BOM. *subagent_files*
    are extra (name, bytes) transcripts whose messages are all sidechain.
    """
    state = new_claude_state()
    ingest_claude_bytes(state, _utf8(text), "main")
    for name, data in subagent_files:
        ingest_claude_bytes(state, _utf8(data), name, is_subagent_file=True)
    return claude_ledger_from_state(state)


def _utf8(data) -> bytes:
    if isinstance(data, str):
        return data.encode("utf-8", "surrogatepass")
    data = bytes(data)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _io.decode_bytes(data)[0].encode("utf-8", "surrogatepass")
    return data


def subagent_paths(transcript_path: str) -> list:
    """<session>/subagents/*.jsonl beside a <session>.jsonl transcript."""
    import os
    base = transcript_path[:-6] if transcript_path.endswith(".jsonl") else transcript_path
    d = os.path.join(base, "subagents")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".jsonl"))
    except OSError:
        return []
    return [os.path.join(d, n) for n in names]


INGEST_CAP = 32 * 1024 * 1024     # bytes read per file per Stop hook


def ingest_claude_transcript(state: dict, path: str, *,
                             cap: int = INGEST_CAP) -> dict:
    """Incrementally ingest *path* (and its subagent files) into *state*.

    Reads each file from its byte-offset checkpoint, at most *cap* new bytes
    per file, and consumes only complete lines, so running it after every
    Stop on a growing transcript gives the same totals as one full parse.
    A transcript that shrank resets its own part of the state. A different
    transcript for the same state (two sessions sharing one TokenMe sid) gets
    its own sub-state; the ledger combines them. A line longer than *cap*
    is skipped and counted as oversized, so the offset never stalls on it.
    UTF-16 files are re-read whole (idempotent per id).
    """
    import hashlib
    import os
    source_id = hashlib.sha256(os.path.abspath(path).encode(
        "utf-8", "surrogatepass")).hexdigest()[:16]
    if state.get("parser_version") != CLAUDE_PARSER_VERSION:
        state.clear()
        state.update(new_claude_state())
    if state.get("source_id") not in (None, source_id):
        _switch_source(state, source_id)
    state["source_id"] = source_id
    files = [("main", path, False)] + [
        ("subagents/" + os.path.basename(p), p, True) for p in subagent_paths(path)]
    for name, p, is_sub in files:
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        fs = _file_state(state, name)
        if size < fs["offset"]:            # rewritten: start this source over
            for k, v in new_claude_state().items():
                if k != "source_id":
                    state[k] = v
            return ingest_claude_transcript(state, path, cap=cap)
        if size == fs["offset"]:
            continue
        with open(p, "rb") as f:
            head = f.read(2)
            if head in (b"\xff\xfe", b"\xfe\xff"):
                f.seek(0)
                data = _utf8(f.read())
                for k in ("lines", "entries", "malformed_lines"):
                    fs[k] = 0
                fs["offset"] = 0
                ingest_claude_bytes(state, data, name, final=False,
                                    is_subagent_file=is_sub)
                fs["offset"] = size
                continue
            f.seek(fs["offset"])
            data = f.read(cap)
            used = ingest_claude_bytes(state, data, name, final=False,
                                       is_subagent_file=is_sub)
            if used == 0 and len(data) >= cap:
                _skip_oversized_line(f, fs, fs["offset"] + len(data))
    return state


_MAX_SOURCES = 16       # transcripts kept per ledger state


def _switch_source(state: dict, source_id: str) -> None:
    """Park the current transcript's sub-state and load *source_id*'s."""
    others = state.get("others")
    if not isinstance(others, dict):
        others = state["others"] = {}
    old = state.get("source_id")
    if old and (state["messages"] or state["files"]):
        others[old] = {"messages": state["messages"], "files": state["files"],
                       "unknown_usage_keys": state["unknown_usage_keys"]}
    sub = others.pop(source_id, None)
    if not isinstance(sub, dict):
        sub = {k: v for k, v in new_claude_state().items()
               if k in ("messages", "files", "unknown_usage_keys")}
    state.update(sub)
    while len(others) >= _MAX_SOURCES:
        others.pop(next(iter(others)))
        state["dropped_sources"] = state.get("dropped_sources", 0) + 1


def _skip_oversized_line(f, fs: dict, pos: int) -> None:
    """Advance past a line longer than the ingest cap (it is never parsed).

    Without a newline yet (the host may still be writing it) nothing moves.
    """
    f.seek(pos)
    while True:
        chunk = f.read(1 << 20)
        if not chunk:
            return
        nl = chunk.find(b"\n")
        if nl >= 0:
            fs["offset"] = pos + nl + 1
            fs["lines"] += 1
            fs["oversized_lines"] = fs.get("oversized_lines", 0) + 1
            return
        pos += len(chunk)
