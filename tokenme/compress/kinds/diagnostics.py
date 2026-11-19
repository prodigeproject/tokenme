"""Kind: compiler and linter diagnostics (tsc, eslint, mypy, pyright, ruff,
flake8, pylint).

The WHOLE input must parse as diagnostics, or it is left alone. Recognised
lines:

* a diagnostic: `path:L:C: msg`, `path:L: msg` (mypy, ruff, flake8,
  pylint), `path(L,C): error TS2322: msg` (tsc), `path:L:C - error TS2322:
  msg` (tsc --pretty), `  L:C  error  msg  rule` under a path heading
  (eslint stylish), `  path:L:C - error: msg (rule)` (pyright);
* a path heading (eslint, pyright), a summary line (`Found 3 errors ...`,
  `✖ 5 problems ...`, `N errors, M warnings`, `Success: no issues found`,
  `All checks passed!`), a blank line;
* a tsc --pretty code frame (`12   const x = 1;` and its `~~~` underline)
  and an indented continuation of the previous diagnostic's message.

Safe level: code-frame lines are elided (each diagnostic line keeps its
file:line:col); everything else stays verbatim. The digest (digest.py)
groups diagnostics per file and collapses repeats of one message.
"""
from __future__ import annotations

import re
from typing import Dict, List, NamedTuple, Optional, Sequence

from ..gates import candidate_from_plan, plan_from_labels, restrict_labels

KIND = "diagnostics"
STRICT_NOISE = ("code frame lines",)
FAILURE_TAIL = 8

_SEV = r"(?:error|warning|warn|note|info|hint|fatal)"
DIAG_RES = (
    # tsc: src/a.ts(12,5): error TS2322: msg
    re.compile(r"^(?P<path>[^\s(][^(]*?)\((?P<line>\d+),(?P<col>\d+)\): (?P<sev>%s) "
               r"(?P<code>TS\d+): (?P<msg>.*)$" % _SEV),
    # tsc --pretty: src/a.ts:12:5 - error TS2322: msg
    re.compile(r"^(?P<path>\S[^:]*?):(?P<line>\d+):(?P<col>\d+) - (?P<sev>%s) "
               r"(?P<code>TS\d+): (?P<msg>.*)$" % _SEV),
    # pyright: "  /p/a.py:12:5 - error: msg (reportX)"
    re.compile(r"^\s+(?P<path>\S[^:]*?|[A-Za-z]:[\\/][^:]*?):(?P<line>\d+):(?P<col>\d+) - "
               r"(?P<sev>%s): (?P<msg>.*?)(?: \((?P<code>\w+)\))?$" % _SEV),
    # mypy / ruff / flake8 / pylint: path:12:5: msg  or  path:12: error: msg
    re.compile(r"^(?P<path>(?:[A-Za-z]:[\\/])?[^\s:][^:]*?):(?P<line>\d+):(?:(?P<col>\d+):)? "
               r"(?P<msg>\S.*)$"),
)
# eslint stylish, under a path heading: "  12:5  error  msg  rule-name"
_ESLINT_RE = re.compile(r"^\s+(?P<line>\d+):(?P<col>\d+)\s+(?P<sev>error|warning)\s+(?P<msg>.*?)"
                        r"(?:\s{2,}(?P<code>[@\w/-]+))?\s*$")
_HEADING_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\.{0,2}[\\/]?)?[\w.@+~-][\w.@+~ \\/-]*\.[A-Za-z]\w{0,9}$")
SUMMARY_RES = (
    re.compile(r"^Found \d+ errors?\b.*$"),
    re.compile(r"^Found \d+ (?:errors?|warnings?|problems?)\.?$"),
    re.compile(r"^[✖×xX] \d+ problems? \(\d+ errors?, \d+ warnings?\)$"),
    re.compile(r"^\s*\d+ errors? and \d+ warnings? potentially fixable with the `--fix` option\.$"),
    re.compile(r"^\d+ errors?, \d+ warnings?, \d+ (?:informations?|notes?)\s*$"),
    re.compile(r"^Success: no issues found in \d+ source files?$"),
    re.compile(r"^All checks passed!$"),
    re.compile(r"^\[\*\] \d+ fixable with the `--fix` option\.?.*$"),
    re.compile(r"^No fixes available .*$"),
    re.compile(r"^Errors\s+Files$"),
    re.compile(r"^\s+\d+\s+\S+:\d+$"),            # tsc --pretty per-file table rows
    re.compile(r"^Your code has been rated at .*$"),
    re.compile(r"^\*{13} Module \S+$"),         # pylint module banner
)
# ruff's default (full) format: "F401 [*] msg" then " --> path:L:C", a code
# frame of "|" lines and an optional "help:" line
_RUFF_HEAD_RE = re.compile(r"^(?P<code>[A-Z]{1,4}\d{2,4})(?: \[\*\])? (?P<msg>\S.*)$")
_ARROW_RE = re.compile(r"^\s*--> (?P<path>\S.*?):(?P<line>\d+):(?P<col>\d+)$")
_RUFF_FRAME_RE = re.compile(r"^\s*(?:\d+\s*)?\|.*$|^\s*(?:help|info|note|= help|= note): .*$|^\s*\.\.\.$")
_TRAILING_CODE_RE = re.compile(r"^(?P<msg>.*?)\s{2,}\[(?P<code>[\w-]+)\]$")
_FRAME_RE = re.compile(r"^\s*\d+\s(?:.*)?$|^\s*\d+$")
_UNDERLINE_RE = re.compile(r"^\s*~+\s*$")
_CONT_RE = re.compile(r"^\s{2,}\S")


class Diag(NamedTuple):
    idx: int
    path: str
    line: str
    col: str
    code: str
    msg: str


def parse(lines: Sequence[str]):
    """(types per line, [Diag]) or None when the input is not diagnostics.
    Types: diag, arrow, heading, summary, frame, cont, blank."""
    types: List[str] = []
    diags: List[Diag] = []
    heading: Optional[str] = None
    pretty = ruff_full = False
    pending = ("", "")                     # ruff full format: (code, msg) awaiting its -->
    for i, l in enumerate(lines):
        if not l.strip():
            types.append("blank")
            continue
        am = _ARROW_RE.match(l)
        if am and types and types[-1] == "pending":
            types[-1] = "diag"
            diags.append(Diag(i - 1, am.group("path").strip(), am.group("line"), am.group("col"),
                              pending[0], pending[1]))
            types.append("arrow")
            ruff_full = True
            continue
        if types and types[-1] == "pending":
            return None
        rh = _RUFF_HEAD_RE.match(l)
        if rh and i + 1 < len(lines) and _ARROW_RE.match(lines[i + 1]):
            pending = (rh.group("code"), rh.group("msg").strip())
            types.append("pending")
            continue
        if ruff_full and _RUFF_FRAME_RE.match(l):
            types.append("frame")
            continue
        if any(rx.match(l) for rx in SUMMARY_RES):
            types.append("summary")
            continue
        m = None
        for k, rx in enumerate(DIAG_RES):
            m = rx.match(l)
            if m:
                pretty = pretty or k == 1
                break
        if m:
            gd = m.groupdict()
            msg, code = gd["msg"].strip(), gd.get("code") or ""
            tm = None if code else _TRAILING_CODE_RE.match(msg)
            if tm:                         # mypy: "msg  [return-value]"
                msg, code = tm.group("msg"), tm.group("code")
            lm = None if code else _RUFF_HEAD_RE.match(msg)
            if lm:                         # ruff/flake8 concise: "F401 [*] msg"
                msg, code = lm.group("msg").strip(), lm.group("code")
            diags.append(Diag(i, gd["path"].strip(), gd["line"], gd.get("col") or "", code, msg))
            types.append("diag")
            continue
        em = _ESLINT_RE.match(l)
        if em and heading is not None:
            diags.append(Diag(i, heading, em.group("line"), em.group("col"),
                              em.group("code") or "", em.group("msg").strip()))
            types.append("diag")
            continue
        if _HEADING_RE.match(l) and (i + 1 < len(lines)) and (
                _ESLINT_RE.match(lines[i + 1]) or DIAG_RES[2].match(lines[i + 1])):
            heading = l.strip()
            types.append("heading")
            continue
        if pretty and diags and (_UNDERLINE_RE.match(l) or _FRAME_RE.match(l)):
            types.append("frame")
            continue
        if diags and _CONT_RE.match(l) and types[-1] in ("diag", "cont"):
            types.append("cont")
            continue
        return None
    if not diags or "pending" in types:
        return None
    return types, diags


def labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    parsed = parse(lines)
    if parsed is None:
        return None
    types, _ = parsed
    return ["code frame lines" if t == "frame" else None for t in types]


def compress(ctx):
    labs = labels(ctx.lines)
    if labs is None:
        return None
    if ctx.failure_mode:
        labs = restrict_labels(labs, STRICT_NOISE, FAILURE_TAIL)
    return candidate_from_plan(ctx, plan_from_labels(ctx.lines, labs, protected=ctx.protected), KIND)


def anchors(lines, cmd=None):
    """Every diagnostic and summary line, verbatim."""
    parsed = parse(lines)
    acc: Dict[str, List[str]] = {}
    if parsed is None:
        return acc
    types, _ = parsed
    for l, t in zip(lines, types):
        if t in ("diag", "summary", "heading", "arrow"):
            acc.setdefault("error_line", []).append(l)
    return acc
