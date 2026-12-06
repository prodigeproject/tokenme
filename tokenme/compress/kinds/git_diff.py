"""Kind: git diff / git show / unified diff.

Only unchanged context lines are elided, and only runs of at least
DIFF_MIN_ELIDE lines that are more than DIFF_KEEP_CONTEXT lines away from a
change. +/- lines, file headers and `\\ No newline` lines are never touched.

A hunk with elided context is split into several hunks, so the output is
still a patch `git apply --check` accepts. Each new hunk header is a marker:

  @@ -10,8 +10,8 @@ [tokenme: hunk header L5 recounted] @@ -10,50 +10,50 @@ f():
  @@ -36,8 +36,8 @@ [tokenme: 20 unchanged context lines elided L16-35]

The first one carries the raw header verbatim after the marker; git apply
ignores everything after the second `@@`. Hunks without elided context and
all other lines are emitted byte-for-byte.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from ..gates import DIFF_MARKER_RE, MARKER_LINE_RE, nothing, range_text, runs
from ..result import Candidate
from . import git_log

KIND = "git_diff"
DIFF_KEEP_CONTEXT = 3
DIFF_MIN_ELIDE = 8

_DF_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DF_HEADER_RES = (
    re.compile(r"^diff --git \S"), re.compile(r"^diff -\S* \S"), re.compile(r"^(?:old|new) mode \d+$"),
    re.compile(r"^(?:deleted|new) file mode \d+$"), re.compile(r"^(?:dis)?similarity index \d+%$"),
    re.compile(r"^(?:rename|copy) (?:from|to) .+$"), re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+(?: \d+)?$"),
    re.compile(r"^--- (?:\S.*)$"), re.compile(r"^\+\+\+ (?:\S.*)$"), re.compile(r"^Binary files .* differ$"),
    re.compile(r"^Only in .+: .+$"),
)
_PART_HDR_RE = re.compile(r"^hunk header L(\d+) recounted$")
_PART_CTX_RE = re.compile(r"^(\d+) unchanged context lines elided L(\d+)(?:-(\d+))?$")


def parse(lines: Sequence[str]) -> Optional[Tuple[List[str], List[Tuple[int, int, int]]]]:
    """(per-line type, [(header index, old start, new start)]) or None.

    Types: pre, hdr, hunk, add, del, ctx, meta. Hunk line counts must match
    the @@ header exactly."""
    n = len(lines)
    start = next((i for i, l in enumerate(lines) if l.startswith("diff ") or
                  (l.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "))), None)
    if start is None:
        return None
    pre = list(lines[:start])
    if any(l.strip() for l in pre) and git_log.parse(pre) is None:
        return None
    types = ["pre"] * start
    hunks: List[Tuple[int, int, int]] = []
    i = start
    while i < n:
        l = lines[i].rstrip("\r")
        if l.startswith("GIT binary patch") or l.startswith("diff --cc") or l.startswith("@@@"):
            return None
        m = _DF_HUNK_RE.match(l)
        if m:
            old = int(m.group(2)) if m.group(2) is not None else 1
            new = int(m.group(4)) if m.group(4) is not None else 1
            hunks.append((i, int(m.group(1)), int(m.group(3))))
            types.append("hunk")
            i += 1
            while old > 0 or new > 0:
                if i >= n:
                    return None
                h = lines[i]
                if h.startswith(" ") or h in ("", "\r"):
                    old -= 1
                    new -= 1
                    types.append("ctx")
                elif h.startswith("-"):
                    old -= 1
                    types.append("del")
                elif h.startswith("+"):
                    new -= 1
                    types.append("add")
                elif h.startswith("\\"):
                    types.append("meta")
                else:
                    return None
                if old < 0 or new < 0:
                    return None
                i += 1
            while i < n and lines[i].startswith("\\"):
                types.append("meta")
                i += 1
            continue
        if any(rx.match(l) for rx in _DF_HEADER_RES):
            types.append("hdr")
            i += 1
            continue
        return None
    return types, hunks


def line_numbers(types: Sequence[str], hunks) -> Dict[int, Tuple[int, int]]:
    """raw index -> (old line, new line) a hunk starting at that line uses."""
    out: Dict[int, Tuple[int, int]] = {}
    n = len(types)
    for h, old, new in hunks:
        k = h + 1
        while k < n and types[k] in ("ctx", "add", "del", "meta"):
            out[k] = (old, new)
            t = types[k]
            if t == "ctx":
                old += 1
                new += 1
            elif t == "del":
                old += 1
            elif t == "add":
                new += 1
            k += 1
    return out


def _elided(types: Sequence[str], protected=frozenset()) -> set:
    elide = set()
    i, n = 0, len(types)
    while i < n:
        if types[i] != "hunk":
            i += 1
            continue
        j = i + 1
        while j < n and types[j] in ("ctx", "add", "del", "meta"):
            j += 1
        body = list(range(i + 1, j))
        if any(types[k] == "meta" for k in body):
            i = j      # `\ No newline` sits on a hunk edge: leave the hunk whole
            continue
        changes = [k for k in body if types[k] in ("add", "del")]
        for run in runs([k for k in body if types[k] == "ctx"]):
            leading = not changes or run[-1] < changes[0]
            trailing = not changes or run[0] > changes[-1]
            head = 0 if leading else DIFF_KEEP_CONTEXT
            tail = 0 if trailing else DIFF_KEEP_CONTEXT
            if leading and trailing:
                head = DIFF_KEEP_CONTEXT
            mid = run[head:len(run) - tail] if tail else run[head:]
            for part in runs([k for k in mid if k not in protected]):
                if len(part) >= DIFF_MIN_ELIDE:
                    elide.update(part)
        i = j
    return elide


def _ctx_part(run: Sequence[int]) -> str:
    return "%d unchanged context lines elided %s" % (len(run), range_text(run)[0])


def _render_hunk(lines, types, h: int, end: int, elide: set, nums) -> List[str]:
    body = list(range(h + 1, end))
    kept = [k for k in body if k not in elide]
    if len(kept) == len(body):
        return [lines[k] for k in range(h, end)]
    eol = "\r" if lines[h].endswith("\r") else ""
    segments = runs(kept)
    gaps = runs([k for k in body if k in elide])
    out: List[str] = []
    for si, seg in enumerate(segments):
        parts = []
        if si == 0:
            parts.append("hunk header L%d recounted" % (h + 1))
        before = [g for g in gaps if g[-1] == seg[0] - 1]
        if before:
            parts.append(_ctx_part(before[0]))
        if si == len(segments) - 1:
            after = [g for g in gaps if g[0] == seg[-1] + 1]
            if after:
                parts.append(_ctx_part(after[0]))
        old_n = sum(1 for k in seg if types[k] in ("ctx", "del"))
        new_n = sum(1 for k in seg if types[k] in ("ctx", "add"))
        a, c = nums[seg[0]]
        head = "@@ -%d,%d +%d,%d @@ [tokenme: %s]" % (a, old_n, c, new_n, "; ".join(parts))
        out.append(head + (" " + lines[h] if si == 0 else eol))
        out.extend(lines[k] for k in seg)
    return out


def compress(ctx):
    lines = ctx.raw_lines
    parsed = parse(lines)
    if parsed is None:
        return None
    types, hunks = parsed
    elide = _elided(types, ctx.protected)
    if not elide:
        return nothing(KIND)
    nums = line_numbers(types, hunks)
    out: List[str] = []
    i, n = 0, len(lines)
    while i < n:
        if types[i] != "hunk":
            out.append(lines[i])
            i += 1
            continue
        j = i + 1
        while j < n and types[j] in ("ctx", "add", "del", "meta"):
            j += 1
        out.extend(_render_hunk(lines, types, i, j, elide, nums))
        i = j
    return Candidate("\n".join(out), True, KIND, "diff", {"elided": sorted(elide)})


def verify(ctx, cand) -> Optional[str]:
    """Exact check, independent of the renderer's bookkeeping: the output is
    a valid diff; the raw lines its markers claim are recounted hunk headers
    or context lines, each claimed once; every other raw line is shown, in
    order; every new header starts at the raw line numbers of its hunk."""
    raw = ctx.raw_lines
    parsed = parse(raw)
    if parsed is None:
        return "diff reparse failed"
    types, hunks = parsed
    out = cand.text.split("\n")
    if parse(out) is None:
        return "output is not a valid diff"
    claimed = set()
    headers: List[Tuple[int, int, int]] = []
    verbatim: List[str] = []
    for line in out:
        m = DIFF_MARKER_RE.match(line.rstrip("\r"))
        if m:
            for part in m.group("body").split("; "):
                ph = _PART_HDR_RE.match(part)
                pc = _PART_CTX_RE.match(part)
                if ph:
                    idxs = [int(ph.group(1)) - 1]
                    want = "hunk"
                elif pc:
                    a = int(pc.group(2))
                    b = int(pc.group(3) or a)
                    idxs = list(range(a - 1, b))
                    if int(pc.group(1)) != len(idxs):
                        return "marker count does not match its range"
                    want = "ctx"
                else:
                    return "unknown diff marker part %r" % part[:40]
                for k in idxs:
                    if k < 0 or k >= len(raw) or types[k] != want or k in claimed:
                        return "marker claims a line it may not drop"
                    claimed.add(k)
            hm = _DF_HUNK_RE.match(line)
            headers.append((len(verbatim), int(hm.group(1)), int(hm.group(3))))
            continue
        if MARKER_LINE_RE.match(line):
            return "unexpected marker in diff"
        verbatim.append(line)
    keep_idx = [i for i in range(len(raw)) if i not in claimed]
    if verbatim != [raw[i] for i in keep_idx]:
        return "shown lines are not the unclaimed raw lines"
    nums = line_numbers(types, hunks)
    for vpos, a, c in headers:
        if vpos >= len(keep_idx) or nums.get(keep_idx[vpos]) != (a, c):
            return "recounted header does not start at its raw line"
    return None


def anchors(lines, cmd=None):
    acc: dict = {}
    for l in lines:
        if l.startswith("diff ") or l.startswith("+++ ") or l.startswith("--- "):
            acc.setdefault("changed_path", []).append(l)
    return acc
