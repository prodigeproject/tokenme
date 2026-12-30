"""Kind: cargo test. Build-progress lines and `... ok` test lines are
elided; failures, panics and `test result:` stay verbatim."""
from __future__ import annotations

import re
from typing import List, Optional, Sequence

from ..gates import candidate_from_plan, plan_from_labels, restrict_labels
from ..patterns import runner_anchors

KIND = "cargo_test"
STRICT_NOISE = ("ok test lines",)
FAILURE_TAIL = 12

_CARGO_BUILD_RE = re.compile(
    r"^\s{2,}(?:(?:Compiling|Checking|Fresh|Documenting) [\w.-]+ v\d+\.\d+\.\d+\S*(?: \(.*\))?"
    r"|Downloaded [\w.-]+ v\d+\.\d+\.\d+\S*|Downloading crates \.\.\.|Downloading [\w.-]+ v\d\S*"
    r"|(?:Updating|Locking|Adding|Blocking|Unpacking) .*)$")
_CARGO_OK_RE = re.compile(r"^test .+ \.\.\. ok$")
_CARGO_RUNNING_RE = re.compile(r"^running \d+ tests?$")
SUMMARY_RE = re.compile(r"^test result: ")
FAILED_ID_RES = (re.compile(r"^test (\S+) \.\.\. FAILED$"), re.compile(r"^---- (\S+) stdout ----$"))


def labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    valid = any(_CARGO_RUNNING_RE.match(l) or SUMMARY_RE.match(l) for l in lines) or (
        any(re.match(r"^error(?:\[E\d+\])?: ", l) for l in lines)
        and any("could not compile" in l for l in lines))
    if not valid:
        return None
    out: List[Optional[str]] = []
    for line in lines:
        if _CARGO_BUILD_RE.match(line):
            out.append("build lines")
        elif _CARGO_OK_RE.match(line):
            out.append("ok test lines")
        else:
            out.append(None)
    return out


def compress(ctx):
    labs = labels(ctx.lines)
    if labs is None:
        return None
    if ctx.failure_mode:
        labs = restrict_labels(labs, STRICT_NOISE, FAILURE_TAIL)
    return candidate_from_plan(ctx, plan_from_labels(ctx.lines, labs, protected=ctx.protected), KIND)


def anchors(lines, cmd=None):
    return runner_anchors(lines, labels(lines), FAILED_ID_RES, (SUMMARY_RE,))
