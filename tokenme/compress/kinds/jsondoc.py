"""Kind: JSON documents (curl, jq, gh --json, kubectl -o json, *.json).

Lossless only: insignificant whitespace is removed, and a uniform array of
flat objects (JSON_TABLE_MIN_ROWS rows or more) can be written once as a key
row plus value rows under a `[tokenme table @tN rows=R]` marker. The gate
decodes the output back and requires the exact same values, number literals
included (1.10 stays 1.10, 1E400 stays 1E400)."""
from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple

from ..gates import count_tokens
from ..result import Candidate

KIND = "json"
JSON_TABLE_MIN_ROWS = 4
_JSON_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[^"\s]+|\s+', re.S)
_TABLE_MARK_RE = re.compile(r"^\[tokenme table @t(\d+) rows=(\d+)\]$")
_PLACEHOLDER_RE = re.compile(r"^@t\d+$")
_WS_RE = re.compile(r"[ \t\r\n]*")


def _canon_decoder():
    return json.JSONDecoder(object_pairs_hook=lambda p: ("o", tuple(p)),
                            parse_float=lambda x: ("f", x), parse_int=lambda x: ("i", x),
                            parse_constant=lambda x: ("c", x))


def _json_stream(text: str) -> Optional[List[Tuple[object, int, int]]]:
    """Parse one or more concatenated JSON values -> [(canon, start, end)]."""
    dec = _canon_decoder()
    out = []
    n = len(text)
    i = _WS_RE.match(text, 0).end()
    while i < n:
        try:
            val, end = dec.raw_decode(text, i)
        except ValueError:
            return None
        out.append((val, i, end))
        i = _WS_RE.match(text, end).end()
    return out or None


def _minify(s: str) -> str:
    return "".join(t for t in _JSON_TOKEN_RE.findall(s) if not t[0].isspace())


def _ser(v) -> str:
    if isinstance(v, tuple):
        if v[0] == "o":
            return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _ser(x) for k, x in v[1]) + "}"
        return v[1]
    if isinstance(v, list):
        return "[" + ",".join(_ser(x) for x in v) + "]"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if v is True:
        return "true"
    if v is False:
        return "false"
    return "null"


def _is_scalar(v) -> bool:
    return not isinstance(v, list) and not (isinstance(v, tuple) and v[0] == "o")


def _all_strings(v, acc: List[str]) -> None:
    if isinstance(v, str):
        acc.append(v)
    elif isinstance(v, list):
        for x in v:
            _all_strings(x, acc)
    elif isinstance(v, tuple) and v[0] == "o":
        for k, x in v[1]:
            acc.append(k)
            _all_strings(x, acc)


def _tabulate(v, tables: List[Tuple[Tuple[str, ...], list]]):
    if isinstance(v, list):
        if (len(v) >= JSON_TABLE_MIN_ROWS and all(isinstance(x, tuple) and x[0] == "o" for x in v)):
            keys = tuple(k for k, _ in v[0][1])
            if len(keys) >= 2 and len(set(keys)) == len(keys) and all(
                    tuple(k for k, _ in x[1]) == keys and all(_is_scalar(y) for _, y in x[1]) for x in v):
                tables.append((keys, v))
                return "@t%d" % len(tables)
        return [_tabulate(x, tables) for x in v]
    if isinstance(v, tuple) and v[0] == "o":
        return ("o", tuple((k, _tabulate(x, tables)) for k, x in v[1]))
    return v


def decode_output(text: str):
    """Inverse of the JSON encodings (used by the gate and tests)."""
    body = text[:-1] if text.endswith("\n") else text
    lines = body.split("\n")
    if len(lines) > 1 and _TABLE_MARK_RE.match(lines[1]):
        dec = _canon_decoder()
        skeleton = dec.decode(lines[0])
        tables = {}
        i = 1
        while i < len(lines):
            m = _TABLE_MARK_RE.match(lines[i])
            if not m:
                raise ValueError("bad table marker")
            name, rows = "@t" + m.group(1), int(m.group(2))
            keys = json.loads(lines[i + 1])
            vals = []
            for rl in lines[i + 2:i + 2 + rows]:
                row = dec.decode("[" + rl + "]")
                if len(row) != len(keys):
                    raise ValueError("bad row width")
                vals.append(("o", tuple(zip(keys, row))))
            if len(vals) != rows:
                raise ValueError("bad row count")
            tables[name] = vals
            i += 2 + rows

        def sub(v):
            if isinstance(v, str) and v in tables:
                return tables[v]
            if isinstance(v, list):
                return [sub(x) for x in v]
            if isinstance(v, tuple) and v[0] == "o":
                return ("o", tuple((k, sub(x)) for k, x in v[1]))
            return v
        return [sub(skeleton)]
    stream = _json_stream(body)
    if stream is None:
        raise ValueError("not json")
    return [v for v, _, _ in stream]


def compress(ctx):
    text = ctx.text[1:] if ctx.text.startswith("﻿") else ctx.text
    stream = _json_stream(text)
    if stream is None:
        return None
    canon = [v for v, _, _ in stream]
    minified = "\n".join(_minify(text[a:b]) for _, a, b in stream)
    best = minified
    if len(stream) == 1:
        strings: List[str] = []
        _all_strings(canon[0], strings)
        if not any(_PLACEHOLDER_RE.match(s) for s in strings):
            tables: List[Tuple[Tuple[str, ...], list]] = []
            skeleton = _tabulate(canon[0], tables)
            if tables:
                parts = [_ser(skeleton)]
                for t, (keys, rows) in enumerate(tables, 1):
                    parts.append("[tokenme table @t%d rows=%d]" % (t, len(rows)))
                    parts.append(json.dumps(list(keys), ensure_ascii=False, separators=(",", ":")))
                    for r in rows:
                        parts.append(",".join(_ser(y) for _, y in r[1]))
                table_text = "\n".join(parts)
                try:
                    table_text.encode("utf-8")
                    if decode_output(table_text) == canon and \
                            count_tokens(table_text, counter=ctx.counter)[0] < \
                            count_tokens(minified, counter=ctx.counter)[0]:
                        best = table_text
                except Exception:
                    pass
    try:
        if decode_output(best) != canon:
            return None
    except Exception:
        return None
    return Candidate(best, False, KIND, "json", {"canon": canon})


def verify(ctx, cand) -> Optional[str]:
    """Decode the output and compare with a fresh parse of the raw text."""
    text = ctx.text[1:] if ctx.text.startswith("﻿") else ctx.text
    stream = _json_stream(text)
    if stream is None:
        return "json reparse failed"
    try:
        return None if decode_output(cand.text) == [v for v, _, _ in stream] else "json roundtrip"
    except Exception as exc:
        return "json decode: %s" % exc.__class__.__name__


def anchors(lines, cmd=None):
    return {}
