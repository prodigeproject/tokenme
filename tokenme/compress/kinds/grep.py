"""Kind: grep / rg / git grep match listings. Matches are grouped by file
under a `path (count)` header with the exact count; past
GREP_MIN_TOTAL_FOR_CAP matches, each file shows its first GREP_CAP_PER_FILE
lines and a `+N more` marker. Context output (-A/-B/-C), counts (-c) and
file lists (-l) are left alone."""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from ..gates import MARKER_LINE_RE, HAS_MARKER_RE, range_text
from ..result import Candidate

KIND = "grep"
GREP_CAP_PER_FILE = 8
GREP_MIN_TOTAL_FOR_CAP = 30
_GREP_FLAT_RE = re.compile(r"^((?:[A-Za-z]:[\\/])?[^:\s][^:]*?):(.*)$")
_GREP_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/])?[\w.@+~,=#()\[\]{}\\/-]+(?: [\w.@+~,=#()\[\]{}\\/-]+)*$")
_GREP_CONTENT_RE = re.compile(r"^\d+:")  # match lines only; context output is rejected earlier
_GREP_MISC_RE = re.compile(r"^(?:Binary file .+ matches|(?:grep|rg|ag|ack|ugrep): .+|.+: binary file matches.*)$")
_GREP_CONTEXT_FLAGS_RE = re.compile(r"^(?:-[ABC]\d*|--(?:after|before)?-?context(?:=.*)?|-[a-zA-Z]*[ABC]\d*)$")
_GREP_LISTING_FLAGS = {"-c", "--count", "-l", "--files-with-matches", "-L", "--files-without-match",
                       "--json", "-o", "--only-matching", "--stats", "--files", "--count-matches",
                       "--vimgrep", "-Z", "--null", "--null-data"}


def groups(lines: Sequence[str], cmd):
    """Parse the WHOLE input into ordered groups {path|None: [(idx, rest)]} plus
    misc line indexes (binary-match notices, tool errors). None = not grep-shaped."""
    flags = cmd.argv[1:] if cmd is not None else ()
    if any(_GREP_CONTEXT_FLAGS_RE.match(a) for a in flags) or any(l == "--" for l in lines):
        return None
    if any(a in _GREP_LISTING_FLAGS for a in flags):
        return None
    nonblank = [i for i, l in enumerate(lines) if l.strip()]
    if not nonblank:
        return None
    grp: Dict[Optional[str], List[Tuple[int, str]]] = {}
    misc: List[int] = []
    first = lines[nonblank[0]]
    heading = ("--heading" in flags) or (
        len(nonblank) > 1 and not _GREP_CONTENT_RE.match(first) and not _GREP_FLAT_RE.match(first)
        and _GREP_CONTENT_RE.match(lines[nonblank[1]]) is not None)
    if heading:
        cur: Optional[str] = None
        prev_blank = True
        for i, l in enumerate(lines):
            if not l.strip():
                prev_blank = True
                continue
            if _GREP_CONTENT_RE.match(l) and cur is not None:
                grp[cur].append((i, l))
            elif prev_blank and not _GREP_CONTENT_RE.match(l) and _GREP_PATH_RE.match(l):
                cur = l
                if cur in grp:
                    return None
                grp[cur] = []
            else:
                return None
            prev_blank = False
        if any(not v for v in grp.values()):
            return None
        return grp, misc
    single = all(_GREP_CONTENT_RE.match(lines[i]) or _GREP_MISC_RE.match(lines[i]) for i in nonblank)
    for i in nonblank:
        l = lines[i]
        if _GREP_MISC_RE.match(l):
            misc.append(i)
            continue
        if single:
            grp.setdefault(None, []).append((i, l))
            continue
        m = _GREP_FLAT_RE.match(l)
        if not m or not _GREP_PATH_RE.match(m.group(1)):
            return None
        grp.setdefault(m.group(1), []).append((i, m.group(2)))
    if any(not lines[i].strip() for i in range(nonblank[0], nonblank[-1])):
        return None  # blank lines inside flat output: not grep-shaped
    paths = [p for p in grp if p is not None]
    if paths and sum(1 for p in paths if re.search(r"[\\/.]", p)) * 2 < len(paths):
        return None
    if len(misc) * 20 > len(nonblank):
        return None
    return grp, misc


def header(path: Optional[str], n: int) -> str:
    return ("%s (%d)" % (path, n)) if path is not None else ("(%d matches)" % n)


def compress(ctx):
    lines = ctx.lines
    parsed = groups(lines, ctx.cmd)
    if parsed is None:
        return None
    grp, misc = parsed
    for items in grp.values():
        for _, rest in items:
            if MARKER_LINE_RE.match(rest) or HAS_MARKER_RE.search(rest):
                return None
    total = sum(len(v) for v in grp.values())
    cap = GREP_CAP_PER_FILE if total >= GREP_MIN_TOTAL_FOR_CAP else 10 ** 9
    out: List[str] = []
    lossy = False
    for path, items in grp.items():
        out.append(header(path, len(items)))
        shown = items if len(items) <= cap + 2 else items[:cap]
        last = max((k for k, (i, _) in enumerate(items) if i in ctx.protected), default=-1)
        if last >= len(shown):     # a match holding a secret is never hidden (gate 3)
            shown = items if last + 1 >= len(items) - 2 else items[:last + 1]
        out.extend(rest for _, rest in shown)
        hidden = items[len(shown):]
        if hidden:
            lossy = True
            rng, contig = range_text([i for i, _ in hidden])
            out.append("[tokenme: +%d more %s%s]" % (len(hidden), "" if contig else "within ", rng))
    out.extend(lines[i] for i in misc)
    return Candidate("\n".join(out), lossy, KIND, "grep")


def verify(ctx, cand) -> Optional[str]:
    """Re-derive groups from raw and walk the output: exact header counts,
    verbatim shown lines (a prefix of the file's matches), exact '+N more'."""
    parsed = groups(ctx.lines, ctx.cmd)
    if parsed is None:
        return "grep reparse failed"
    grp, misc = parsed
    out = cand.text.split("\n")
    pos = 0
    for path, items in grp.items():
        rests = [r for _, r in items]
        if pos >= len(out) or out[pos] != header(path, len(rests)):
            return "missing/incorrect header for %s" % path
        pos += 1
        shown = 0
        while shown < len(rests) and pos < len(out) and not MARKER_LINE_RE.match(out[pos]):
            if out[pos] != rests[shown]:
                return "content mismatch for %s" % path
            shown += 1
            pos += 1
        if shown < len(rests):
            mk = MARKER_LINE_RE.match(out[pos]) if pos < len(out) else None
            if not mk or not mk.group("plus") or int(mk.group("n")) != len(rests) - shown:
                return "hidden count mismatch for %s" % path
            pos += 1
    for i in misc:
        if pos >= len(out) or out[pos] != ctx.lines[i]:
            return "misc line missing"
        pos += 1
    if pos != len(out):
        return "trailing output"
    return None


def anchors(lines, cmd=None):
    acc: dict = {}
    parsed = groups(lines, cmd)
    if parsed is not None:
        grp, misc = parsed
        for path, items in grp.items():
            acc.setdefault("grep_file_count", []).append(header(path, len(items)))
        for i in misc:
            acc.setdefault("error_line", []).append(lines[i])
    return acc
