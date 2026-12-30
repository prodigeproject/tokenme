"""Record-only per-tool extractors for hook payloads (P1-3, TM-01).

extract(tool_name, tool_input, tool_response) returns the (channel, text)
pairs of one tool result that entered the model's context, or None when the
shape is not one TokenMe knows. observe(payload) turns a whole hook payload
into one observation: the event kind, layer, tool label, channels and
descriptive extras. Shapes follow the Claude Code tool results seen in real
transcripts (Bash, Read, Grep, Glob, MCP, WebFetch, Write/Edit/MultiEdit/
NotebookEdit) and the documented failure and Stop payloads.

This is a record-only path: nothing here knows the size of the output before
the host truncated it, so `raw` stays unknown and an event built from an
observation can never be 'measured'. An unknown shape becomes kind
'unrecognized_shape' with key names only (no values), so a drifting host
format shows up as a counter in `tokenme report` instead of silent zeros.

Stdlib only and import-light: the hooks import this on every tool call.
"""
from __future__ import annotations

import re

FAILURE_EVENT = "PostToolUseFailure"     # hostcaps.FAILURE_EVENT (P1-1)
STOP_EVENTS = ("Stop", "SubagentStop")
MODEL_REQUEST_EVENT = "PostModelRequest"  # Codex (P1-4)
BATCH_EVENT = "PostToolBatch"            # hostcaps.BATCH_EVENT (P1-1, P3-5)
WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
# events whose payload carries model-visible text; "" is a payload without a
# hook_event_name (older hosts, direct calls)
_TEXT_EVENTS = ("PostToolUse", FAILURE_EVENT) + STOP_EVENTS

# key names stored for an unrecognized shape: identifier-like only, so a
# dict keyed by content (file names, messages) cannot leak through its keys
_SAFE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_MAX_KEYS = 32


def _s(value) -> str | None:
    return value if isinstance(value, str) else None


def _lines(value) -> str | None:
    """A list of strings (filenames) as newline-joined text, else None."""
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return "\n".join(value)
    return None


def _blocks(blocks, extra: dict):
    """MCP-style content blocks: text pairs; other block types are counted."""
    pairs = []
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
            pairs.append(("content[].text", b["text"]))
        elif isinstance(b, str):
            pairs.append(("content[]", b))
        else:
            kind = b.get("type") if isinstance(b, dict) else type(b).__name__
            kind = kind if isinstance(kind, str) and _SAFE_KEY.fullmatch(kind) else "other"
            extra.setdefault("non_text", {})
            extra["non_text"][kind] = extra["non_text"].get(kind, 0) + 1
    return pairs


def _bash(resp, extra: dict):
    if isinstance(resp, str):
        return [("output", resp)]
    if not isinstance(resp, dict):
        return None
    out, err = _s(resp.get("stdout")), _s(resp.get("stderr"))
    if out is None and err is None:
        return None
    if isinstance(resp.get("interrupted"), bool):
        extra["interrupted"] = resp["interrupted"]
    # stderr is kept even when stdout is non-empty (wf2), and alone (TM-01)
    return [(name, text) for name, text in (("stdout", out), ("stderr", err)) if text]


def _read(resp, extra: dict):
    if not isinstance(resp, dict) or not isinstance(resp.get("file"), dict):
        return None
    f = resp["file"]
    if isinstance(f.get("numLines"), int) and not isinstance(f.get("numLines"), bool):
        extra["numLines"] = f["numLines"]
    if isinstance(f.get("content"), str):
        return [("file.content", f["content"])]
    if isinstance(f.get("cells"), list):          # a notebook read
        src = []
        for c in f["cells"]:
            v = c.get("source") if isinstance(c, dict) else None
            if isinstance(v, list):
                v = "".join(x for x in v if isinstance(x, str))
            if isinstance(v, str) and v:
                src.append(v)
        return [("file.cells[].source", "\n".join(src))] if src else []
    if "base64" in f:                             # image, PDF page
        kind = resp.get("type")
        kind = kind if isinstance(kind, str) and _SAFE_KEY.fullmatch(kind) else "binary"
        extra["non_text"] = {kind: 1}
        return []
    return None


def _grep(resp, extra: dict):
    if isinstance(resp, str):
        return [("output", resp)]
    if not isinstance(resp, dict):
        return None
    mode = resp.get("mode")
    if isinstance(mode, str) and _SAFE_KEY.fullmatch(mode):
        extra["mode"] = mode
    content, names = _s(resp.get("content")), _lines(resp.get("filenames"))
    if mode == "files_with_matches":
        return [("filenames", names)] if names else ([] if names is not None else None)
    if mode == "count":
        if content is not None:
            return [("count", content)] if content else []
        n = resp.get("numMatches")
        return [("count", str(n))] if isinstance(n, int) else None
    if content is not None:                       # "content" mode (or no mode)
        return [("content", content)] if content else []
    if names is not None:
        return [("filenames", names)] if names else []
    return None


def _glob(resp, extra: dict):
    if not isinstance(resp, dict):
        return [("output", resp)] if isinstance(resp, str) else None
    names = _lines(resp.get("filenames"))
    if names is None:
        return None
    if isinstance(resp.get("truncated"), bool):
        extra["truncated"] = resp["truncated"]
    return [("filenames", names)] if names else []


def _mcp(resp, extra: dict):
    if isinstance(resp, str):
        return [("output", resp)]
    if isinstance(resp, list):
        return _blocks(resp, extra)
    if isinstance(resp, dict) and isinstance(resp.get("content"), list):
        return _blocks(resp["content"], extra)
    if isinstance(resp, dict) and isinstance(resp.get("content"), str):
        return [("content", resp["content"])] if resp["content"] else []
    return None


def _webfetch(resp, extra: dict):
    if isinstance(resp, str):
        return [("output", resp)]
    if isinstance(resp, dict) and isinstance(resp.get("result"), str):
        if isinstance(resp.get("code"), int):
            extra["code"] = resp["code"]
        return [("result", resp["result"])] if resp["result"] else []
    return None


def _written(tool: str, tool_input) -> list | None:
    """Write/Edit/MultiEdit/NotebookEdit: the content written, from the input."""
    if not isinstance(tool_input, dict):
        return None
    if tool == "Write":
        v = _s(tool_input.get("content"))
        return None if v is None else ([("content", v)] if v else [])
    if tool == "Edit":
        v = _s(tool_input.get("new_string"))
        return None if v is None else ([("new_string", v)] if v else [])
    if tool == "MultiEdit":
        edits = tool_input.get("edits")
        if not isinstance(edits, list):
            return None
        parts = [e["new_string"] for e in edits
                 if isinstance(e, dict) and isinstance(e.get("new_string"), str)]
        text = "\n".join(p for p in parts if p)
        return [("edits[].new_string", text)] if text else []
    if tool == "NotebookEdit":
        v = _s(tool_input.get("new_source"))
        if v is None:
            # edit_mode=delete carries no source: a recognised, empty write
            return [] if tool_input.get("edit_mode") == "delete" else None
        return [("new_source", v)] if v else []
    return None


def _generic(resp, extra: dict):
    """Unknown tool name: the shapes every host uses, else None."""
    if isinstance(resp, str):
        return [("output", resp)]
    if isinstance(resp, list):
        return _blocks(resp, extra)
    if not isinstance(resp, dict):
        return None
    if "stdout" in resp or "stderr" in resp:
        return _bash(resp, extra)
    if isinstance(resp.get("content"), list):
        return _blocks(resp["content"], extra)
    for key in ("content", "text", "output", "result"):
        if isinstance(resp.get(key), str):
            return [(key, resp[key])] if resp[key] else []
    return None


_EXTRACTORS = {"Bash": _bash, "Read": _read, "Grep": _grep, "Glob": _glob,
               "WebFetch": _webfetch}


def _extract(tool_name, tool_input, tool_response, extra: dict):
    tool = tool_name if isinstance(tool_name, str) else ""
    if tool in WRITE_TOOLS:
        return _written(tool, tool_input)
    if tool.startswith("mcp__"):
        return _mcp(tool_response, extra)
    fn = _EXTRACTORS.get(tool)
    if fn is not None:
        return fn(tool_response, extra)
    return _generic(tool_response, extra)


def extract(tool_name, tool_input, tool_response):
    """(channel, text) pairs of one tool result, or None for an unknown shape.

    An empty list means a recognised shape with no text (empty stdout, an
    image Read, a Glob with no matches).
    """
    return _extract(tool_name, tool_input, tool_response, {})


def key_names(value) -> list:
    """Sorted identifier-like key names of a dict (never values), capped."""
    if not isinstance(value, dict):
        return []
    keys = sorted(k for k in value if isinstance(k, str) and _SAFE_KEY.fullmatch(k))
    return keys[:_MAX_KEYS]


def _type_name(value) -> str:
    return {dict: "object", list: "array", str: "string", bool: "boolean",
            type(None): "null"}.get(type(value), "number"
                                    if isinstance(value, (int, float)) else "other")


def _tool_label(payload: dict) -> str:
    tool = payload.get("tool_name") or payload.get("tool") or "tool"
    return str(tool)[:60]


def _legacy_response(payload: dict):
    """Stop-like payloads from older hosts: assistant text under other keys."""
    for key in ("last_assistant_message", "assistant_message", "response",
                "content", "text", "output", "message"):
        v = payload.get(key)
        if isinstance(v, str) and v:
            return key, v
        if isinstance(v, list):
            texts = [b.get("text", "") for b in v if isinstance(b, dict)]
            joined = " ".join(t for t in texts if isinstance(t, str) and t)
            if joined:
                return key, joined
    return None


def observe(payload) -> dict | None:
    """One observation for a hook payload, or None when there is nothing to do.

    Keys: kind, layer, label, channels [(name, text)], extra {} and, for a
    Stop payload, transcript_path. kind is 'tool_call', 'response' or
    'unrecognized_shape'; extra['status'] is 'failure_event' for the failure
    event. observed_by names the hook event that delivered the payload.
    """
    if not isinstance(payload, dict):
        return None
    event = payload.get("hook_event_name")
    event = event if isinstance(event, str) else ""
    extra: dict = {"observed_by": "hook:" + (event or "unknown")[:40]}
    if event and event not in _TEXT_EVENTS:
        return None     # PreToolUse, PostModelRequest (entry.py), ...: no text
    tool = payload.get("tool_name") or payload.get("tool")
    tool = tool if isinstance(tool, str) else None

    if event == FAILURE_EVENT:
        extra["status"] = "failure_event"
        if isinstance(payload.get("is_interrupt"), bool):
            extra["interrupted"] = payload["is_interrupt"]
        err = _s(payload.get("error"))
        if err is None:
            return {"kind": "unrecognized_shape", "layer": 3,
                    "label": _tool_label(payload), "channels": [],
                    "extra": dict(extra, keys=key_names(payload),
                                  shape=_type_name(payload.get("error")))}
        return {"kind": "tool_call", "layer": 3, "label": _tool_label(payload),
                "channels": [("error", err)] if err else [], "extra": extra}

    if event in STOP_EVENTS or (tool is None and "tool_response" not in payload
                                and "tool_input" not in payload):
        obs = {"kind": "response", "layer": 1, "label": "response",
               "channels": [], "extra": extra}
        found = _legacy_response(payload)
        if found:
            obs["channels"] = [found]
        tp = payload.get("transcript_path")
        if event in STOP_EVENTS and isinstance(tp, str) and tp:
            obs["transcript_path"] = tp
        return obs

    if tool in WRITE_TOOLS:
        pairs = _written(tool, payload.get("tool_input"))
        if pairs is None:
            return {"kind": "unrecognized_shape", "layer": 2,
                    "label": f"write:{tool}", "channels": [],
                    "extra": dict(extra, keys=key_names(payload.get("tool_input")),
                                  shape=_type_name(payload.get("tool_input")))}
        return {"kind": "response", "layer": 2, "label": f"write:{tool}",
                "channels": pairs, "extra": extra}

    resp = payload.get("tool_response")
    if resp is None:
        for key in ("toolResult", "output", "stdout", "result"):   # older hosts
            if payload.get(key) is not None:
                resp = payload[key]
                break
    pairs = _extract(tool, payload.get("tool_input"), resp, extra)
    if pairs is None:
        return {"kind": "unrecognized_shape", "layer": 3,
                "label": _tool_label(payload), "channels": [],
                "extra": dict(extra, keys=key_names(resp), shape=_type_name(resp))}
    return {"kind": "tool_call", "layer": 3, "label": _tool_label(payload),
            "channels": pairs, "extra": extra}


def joined_text(obs: dict | None) -> str:
    """All channel text of an observation, joined by newlines."""
    if not obs:
        return ""
    return "\n".join(text for _, text in obs.get("channels", ()) if text)


def batch_visible(payload) -> dict:
    """{tool_use_id: model-visible text} of a PostToolBatch payload (P3-5).

    tool_calls[].tool_response there is what the model receives in the
    tool_result block: a string or a content-block array (text blocks are
    joined by newlines; other blocks are skipped). Calls without a string
    tool_use_id are ignored.
    """
    if not isinstance(payload, dict) or payload.get("hook_event_name") != BATCH_EVENT:
        return {}
    calls = payload.get("tool_calls")
    out: dict = {}
    for call in calls if isinstance(calls, list) else ():
        if not isinstance(call, dict) or not isinstance(call.get("tool_use_id"), str):
            continue
        resp = call.get("tool_response")
        if isinstance(resp, str):
            out[call["tool_use_id"]] = resp
        elif isinstance(resp, list):
            pairs = _blocks(resp, {})
            out[call["tool_use_id"]] = "\n".join(t for _, t in pairs)
    return out
