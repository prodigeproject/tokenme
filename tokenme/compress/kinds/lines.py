"""Kinds: log (timestamped records) and generic (unknown programs).

Both are opt-in (compress(..., kinds=...) or TOKENME_COMPRESS_KINDS): their
thresholds were tuned on a dev corpus, and the generic kind can fold data
rows that a user asked for. Error and warning lines, tracebacks, stack
traces and panics stay verbatim and atomic, as do the head and the tail
(longer when the run failed or its status is unknown). Runs of lines that
differ only in numbers or hex ids are folded into one template line with an
exact count; byte-identical warning repeats are counted.
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Sequence, Tuple

from ..gates import Plan, candidate_from_plan, worth_eliding
from ..patterns import (FILELINE_RE, PYFRAME_RE, is_error_line, is_warn_line, token_anchors,
                        uniq, EXC_RE, FAIL_RE)

_LOG_START_RE = re.compile(
    r"^(?:\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?"
    r"|\[?\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}"
    r"|[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}"
    r"|\[?\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\]?\s"
    r"|\d{10}(?:\.\d+)?\s"
    r"|[IWEFD]\d{4} \d{2}:\d{2}:\d{2}"
    r"|\[?(?:TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|FATAL|CRITICAL|SEVERE)\]?[\s:]"
    r"|\{\"(?:time|ts|timestamp|level|@timestamp|msg|message|severity)\""
    r"|[\w.-]+\s+\|\s)")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HEXRUN_RE = re.compile(r"(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{6,}(?![0-9A-Za-z])")
_DIGITS_RE = re.compile(r"\d+")
_TB_START_RE = re.compile(r"^\s*Traceback \(most recent call last\):\s*$")
_TB_CHAIN_RE = re.compile(r"^(?:During handling of the above exception|The above exception was the direct cause)")
_STACK_FRAME_RE = re.compile(r"^\s+at \S|^\s*\.\.\. \d+ more\s*$|^Caused by: |^\s+\.\.\. \d+ (?:more|common frames)")
_PANIC_RE = re.compile(r"\bpanicked at\b|^panic: |^goroutine \d+ \[")
LOG_HEAD = 5
LOG_TAIL = 10
LOG_TAIL_FAILING = 20
LOG_MIN_GROUP = 3
GENERIC_MIN_RUN = 6
GENERIC_TAIL = 8
GENERIC_TAIL_FAILING = 12
GENERIC_MIN_IDENTICAL = 3


def atomic_blocks(lines: Sequence[str]) -> List[Tuple[int, int]]:
    """Inclusive (start, end) spans of tracebacks / stack traces / panics."""
    blocks: List[Tuple[int, int]] = []
    n = len(lines)
    i = 0
    while i < n:
        l = lines[i]
        if _TB_START_RE.match(l):
            j = i + 1
            while j < n:
                cur = lines[j]
                if cur[:1].isspace() and cur.strip():
                    j += 1
                    continue
                if _TB_START_RE.match(cur) or _TB_CHAIN_RE.match(cur):
                    j += 1
                    continue
                if not cur.strip():
                    nxt = lines[j + 1] if j + 1 < n else ""
                    if _TB_CHAIN_RE.match(nxt) or _TB_START_RE.match(nxt):
                        j += 1
                        continue
                    break
                # exception line ends the block, unless a chained traceback follows
                end = j
                k = j + 1
                if k + 1 < n and not lines[k].strip() and _TB_CHAIN_RE.match(lines[k + 1]):
                    j = k
                    continue
                j = end + 1
                break
            blocks.append((i, min(j, n) - 1))
            i = j
            continue
        if _PANIC_RE.search(l):
            j = i + 1
            while j < n and lines[j].strip():
                j += 1
            blocks.append((i, j - 1))
            i = j
            continue
        if i + 1 < n and _STACK_FRAME_RE.match(lines[i + 1]) and (EXC_RE.search(l) or FAIL_RE.search(l)):
            j = i + 1
            while j < n and (_STACK_FRAME_RE.match(lines[j])):
                j += 1
            blocks.append((i, j - 1))
            i = j
            continue
        i += 1
    return blocks


def _mask_token(tok: str) -> str:
    if FILELINE_RE.search(tok):
        return tok
    t = _UUID_RE.sub("*", tok)
    t = _HEXRUN_RE.sub("*", t)
    return _DIGITS_RE.sub("*", t)


def _template_key(line: str) -> Tuple[str, ...]:
    return tuple(_mask_token(t) for t in line.split())


def _render_template(members: Sequence[str]) -> str:
    rows = [m.split() for m in members]
    out: List[str] = []
    for p in range(len(rows[0])):
        vals = [r[p] for r in rows]
        first = vals[0]
        distinct = uniq(vals)
        if len(distinct) == 1:
            out.append(first)
            continue
        if len(distinct) <= 3:
            pre = os.path.commonprefix(distinct)
            suf = os.path.commonprefix([d[len(pre):][::-1] for d in distinct])[::-1]
            mids = [d[len(pre):len(d) - len(suf)] for d in distinct]
            out.append("%s{%s}%s" % (pre, "|".join(mids), suf))
            continue
        masked = _mask_token(first)
        if masked.count("*") == 1:
            pre, post = masked.split("*")
            cores = []
            for v in vals:
                core = v[len(pre):len(v) - len(post)] if post else v[len(pre):]
                if not core.isdigit() or not v.startswith(pre) or not v.endswith(post):
                    cores = []
                    break
                cores.append(core)
            if cores:
                lo = min(cores, key=lambda c: (int(c), c))
                hi = max(cores, key=lambda c: (int(c), c))
                out.append("%s%s..%s%s" % (pre, lo, hi, post))
                continue
        out.append(masked)
    return " ".join(out)


def log_shaped(lines: Sequence[str]) -> bool:
    nonblank = [l for l in lines if l.strip()]
    if len(nonblank) < 8:
        return False
    starts = sum(1 for l in nonblank if _LOG_START_RE.match(l))
    return starts * 10 >= len(nonblank) * 6


def _protected(lines: Sequence[str], head: int, tail: int) -> List[bool]:
    n = len(lines)
    keep = [False] * n
    for a, b in atomic_blocks(lines):
        for k in range(a, b + 1):
            keep[k] = True
    for k in range(min(head, n)):
        keep[k] = True
    for k in range(max(0, n - tail), n):
        keep[k] = True
    for k, l in enumerate(lines):
        if is_error_line(l) or PYFRAME_RE.search(l):
            keep[k] = True
    return keep


def _rle_identical_warn(lines: Sequence[str], limit: int, atomic: set, plan: Plan,
                        used: List[bool]) -> None:
    """Byte-identical consecutive warn-only lines before `limit`: keep the first,
    elide the exact repeats with an exact count. Error lines are never RLE'd."""
    i = 0
    while i < limit:
        l = lines[i]
        if used[i] or i in atomic or not l.strip() or not is_warn_line(l) or is_error_line(l):
            i += 1
            continue
        j = i + 1
        while j < limit and lines[j] == l and not used[j] and j not in atomic:
            j += 1
        if j - i >= GENERIC_MIN_IDENTICAL and worth_eliding(lines, list(range(i + 1, j)), "identical lines"):
            plan.keep(i)
            plan.elide(list(range(i + 1, j)), "identical lines")
            for k in range(i, j):
                used[k] = True
        i = j


def compress_generic(ctx):
    lines = ctx.lines
    if log_shaped(lines):
        return _log_compress(ctx, "log")
    n = len(lines)
    tail = GENERIC_TAIL_FAILING if ctx.failing else GENERIC_TAIL
    keep = _protected(lines, 0, tail)
    atomic = {k for a, b in atomic_blocks(lines) for k in range(a, b + 1)}
    for k, l in enumerate(lines):
        if is_warn_line(l):
            keep[k] = True
    plan = Plan(n)
    used = [False] * n
    tail_start = max(0, n - tail)
    _rle_identical_warn(lines, tail_start, atomic, plan, used)
    i = 0
    while i < n:
        if used[i]:
            i += 1
            continue
        if keep[i]:
            plan.keep(i)
            used[i] = True
            i += 1
            continue
        key = _template_key(lines[i])
        j = i + 1
        while j < n and not keep[j] and not used[j] and _template_key(lines[j]) == key:
            j += 1
        if j - i >= GENERIC_MIN_RUN and any(re.search(r"[A-Za-z]{2}", t) for t in key):
            plan.keep(i)
            plan.elide(list(range(i + 1, j - 1)), "similar lines")
            plan.keep(j - 1)
        else:
            for k in range(i, j):
                plan.keep(k)
        for k in range(i, j):
            used[k] = True
        i = j
    return candidate_from_plan(ctx, plan, "generic")


def _log_compress(ctx, kind: str):
    lines = ctx.lines
    n = len(lines)
    # records: a LOG_START line plus following continuation lines
    rec_of = [0] * n
    rid = -1
    for k, l in enumerate(lines):
        if _LOG_START_RE.match(l) or rid < 0:
            rid += 1
        rec_of[k] = rid
    records: Dict[int, List[int]] = {}
    for k in range(n):
        records.setdefault(rec_of[k], []).append(k)
    keep = _protected(lines, LOG_HEAD, LOG_TAIL_FAILING if ctx.failing else LOG_TAIL)
    boundary = [False] * n
    for idxs in records.values():
        err = any(is_error_line(lines[k]) for k in idxs)
        warn = any(is_warn_line(lines[k]) for k in idxs)
        if err or warn or len(idxs) > 1 or any(keep[k] for k in idxs):
            for k in idxs:
                keep[k] = True
            if err or warn:
                for k in idxs:
                    boundary[k] = True
    plan = Plan(n)
    seg: List[int] = []

    def flush_segment() -> None:
        groups: Dict[Tuple[str, ...], List[int]] = {}
        for k in seg:
            groups.setdefault(_template_key(lines[k]), []).append(k)
        for key, idxs in groups.items():
            if len(idxs) >= LOG_MIN_GROUP and key:
                plan.group(idxs, _render_template([lines[k] for k in idxs]))
            else:
                for k in idxs:
                    plan.keep(k)
        del seg[:]

    for k in range(n):
        if keep[k]:
            if boundary[k]:
                flush_segment()
            plan.keep(k)
        else:
            seg.append(k)
    flush_segment()
    return candidate_from_plan(ctx, plan, kind)


def compress_log(ctx):
    if log_shaped(ctx.lines):
        return _log_compress(ctx, "log")
    return compress_generic(ctx)


def anchors(lines, cmd=None):
    acc: dict = {}
    for l in lines:
        if is_error_line(l) or is_warn_line(l):
            acc.setdefault("error_line", []).append(l)
        token_anchors(l, ("fileline", "pyframe"), acc)
    return acc
