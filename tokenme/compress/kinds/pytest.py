"""Kind: pytest output (-q, default and -v). Pass lines and the session
header are elided; failure sections and the summary stay verbatim."""
from __future__ import annotations

import re
from typing import List, Optional, Sequence

from ..gates import candidate_from_plan, plan_from_labels, restrict_labels
from ..patterns import FAIL_RE, runner_anchors

KIND = "pytest"
# Labels elided in failure mode: pure pass results, nothing else.
STRICT_NOISE = ("PASSED lines", "progress lines")
FAILURE_TAIL = 12

_PT_EQ_RE = re.compile(r"^={3,}(?: (.*?) )?={3,}$|^={6,}$")
_PT_COUNTS_RE = re.compile(
    r"^(?:\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?|rerun|selected)"
    r"(?:, | and )?)+ in \d+(?:\.\d+)?s(?: \(\d+:\d\d:\d\d(?:\.\d+)?\))?$|^no tests ran in \d+(?:\.\d+)?s$")
_PT_HEADER_RE = re.compile(
    r"^(?:platform \S+ -- Python |cachedir: |rootdir: |configfile: |inifile: |plugins: |testpaths: |"
    r"hypothesis profile |Using --randomly-seed=|benchmark: |django: |cov: |metadata: |asyncio: |"
    r"anyio |created: |timeout: |timeout method: |timeout func_only: |sensitiveurl: |"
    r"Test order randomisation|collecting \.\.\.\s*$)")
_PT_KV_RE = re.compile(r"^[a-z][\w.-]*: \S")
_PT_COLLECTED_RE = re.compile(r"^(?:collecting \.\.\. )?collected \d+ items?")
_PT_PROG_PASS_RE = re.compile(r"^(?:\S+\.\w+ )?[.sx]+\s*(?:\[\s*\d+(?:%|/\d+)\])?$")
_PT_V_PASS_RE = re.compile(
    r"^(?:\[gw\d+\] (?:\[\s*\d+%\] )?PASSED \S+.*|\S+::\S.*? PASSED(?:\s+\[\s*\d+(?:%|/\d+)\])?\s*|PASSED \S+::\S+.*)$")
FAILED_ID_RES = (
    re.compile(r"^(?:FAILED|ERROR) (\S+)"),
    re.compile(r"^(\S+::\S+?) (?:FAILED|ERROR)\b"),
    re.compile(r"^_{2,} (\S.*?) _{2,}$"),
)


def labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    """None if the input is not pytest output; else per-line elision labels."""
    has_counts = False
    has_start = False
    out: List[Optional[str]] = []
    section: Optional[str] = None
    for line in lines:
        m = _PT_EQ_RE.match(line)
        if m:
            title = (m.group(1) or "").strip()
            low = title.lower()
            if _PT_COUNTS_RE.match(title):
                has_counts = True
                section = "summary"
                out.append(None)
            elif "test session starts" in low:
                has_start = True
                section = "header"
                out.append("header lines")
            elif low == "passes":
                section = "passes"
                out.append("PASSES-section lines")
            else:
                section = low or section
                out.append(None)
            continue
        if section not in (None, "progress", "passes") and _PT_COUNTS_RE.match(line):
            # -q prints its counts bare, after the failures and short summary
            has_counts = True
            out.append(None)
            continue
        if FAIL_RE.search(line) and section in (None, "header", "progress"):
            if not (_PT_V_PASS_RE.match(line) or _PT_PROG_PASS_RE.match(line)):
                out.append(None)
                if section == "header":
                    section = "progress"
                continue
        if section == "header":
            if _PT_COLLECTED_RE.match(line):
                section = "progress"
                out.append(None)
                continue
            if _PT_HEADER_RE.match(line) or _PT_KV_RE.match(line):
                out.append("header lines")
                continue
            if not line.strip():
                out.append("header lines")
                continue
            section = "progress"
        if section in (None, "progress"):
            if _PT_COUNTS_RE.match(line):
                has_counts = True
                out.append(None)
            elif line and _PT_PROG_PASS_RE.match(line):
                out.append("progress lines")
            elif _PT_V_PASS_RE.match(line):
                out.append("PASSED lines")
            else:
                out.append(None)
            continue
        if section == "passes":
            out.append("PASSES-section lines")
            continue
        if section == "short test summary info" and _PT_V_PASS_RE.match(line):
            out.append("PASSED lines")
            continue
        out.append(None)
    if not (has_counts or has_start):
        return None
    return out


def compress(ctx):
    labs = labels(ctx.lines)
    if labs is None:
        return None
    if ctx.failure_mode:
        labs = restrict_labels(labs, STRICT_NOISE, FAILURE_TAIL)
    return candidate_from_plan(ctx, plan_from_labels(ctx.lines, labs, protected=ctx.protected), KIND)


def _summary_banner(line: str) -> bool:
    m = _PT_EQ_RE.match(line)
    return bool(m and _PT_COUNTS_RE.match(m.group(1) or ""))


def anchors(lines, cmd=None):
    return runner_anchors(lines, labels(lines), FAILED_ID_RES, (_PT_COUNTS_RE,), _summary_banner)
