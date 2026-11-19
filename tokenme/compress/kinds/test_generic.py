"""Kind: other test runners (jest, go test, unittest, TAP, rspec, ...).
Summary-line driven: without a recognised summary line the input is left
alone. Passing-test lines are elided; everything else stays verbatim."""
from __future__ import annotations

import re
from typing import List, Optional, Sequence

from ..gates import candidate_from_plan, plan_from_labels, restrict_labels
from ..patterns import FAIL_RE, runner_anchors

KIND = "test_generic"
STRICT_NOISE = ("passing lines",)
FAILURE_TAIL = 12

_GT_PASS_RES = (
    re.compile(r"^\s*(?:PASS|PASSED|ok|OK|✓|✔|√)(?::\s*|\s+)(?!\s*$)(?!\S+\s+(?:[\d.]+s|\(cached\))\s*$)\S.*$"),
    re.compile(r"^=== (?:RUN|PAUSE|CONT|NAME)\s+\S+\s*$"),
    re.compile(r"^\s*--- PASS: \S+ \([\d.]+s\)\s*$"),
    re.compile(r"^\s+[✓✔√] .+$"),
    re.compile(r"^ok \d+(?: -)?(?! .*# (?:SKIP|TODO))(?: .*)?$"),
    re.compile(r"^\S+ \([\w.]+\)(?: \S.*)? \.\.\. ok$"),
    re.compile(r"^\s+Passed \S.*\[\s*[\d.]+ m?s\]$"),
    re.compile(r"^[.]{3,}\s*(?:\d+ / \d+ \(\s*\d+%\))?$"),
)
SUMMARY_RES = (
    re.compile(r"^\s*\d+ of \d+ (?:tests? )?(?:failed|passed)\b"),
    re.compile(r"^\s*Tests?:\s+.*\d+ (?:passed|failed|total)"),
    re.compile(r"^\s*Test Suites?:\s+"),
    re.compile(r"^\s*\d+ (?:passing|failing|pending)\b"),
    re.compile(r"^(?:ok|FAIL|---)\s+\S+\s+(?:[\d.]+s|\(cached\))"),
    re.compile(r"^(?:PASS|FAIL)\s*$"),
    re.compile(r"^Ran \d+ tests? in [\d.]+s$"),
    re.compile(r"^(?:OK|FAILED)(?: \(.*\))?$"),
    re.compile(r"^#\s*(?:tests|pass|fail|skip|todo)\s+\d+$"),
    re.compile(r"^\s*Tests run: \d+, Failures: \d+"),
    re.compile(r"^\s*(?:Passed|Failed)!\s+-\s+Failed:\s+\d+"),
    re.compile(r"^\d+ examples?, \d+ failures?"),
    re.compile(r"^(?:OK|FAILURES!) \(\d+ tests?"),
    re.compile(r"^\s*Tests: \d+, Assertions: \d+"),
    re.compile(r"^\s*(?:\d+ (?:tests? )?(?:passed|failed|skipped|errors?|todo)(?:,\s*|\s+|$)){2,}"),
    re.compile(r"^\s*test result: "),
)
FAILED_ID_RES = (
    re.compile(r"^\s*(?:FAIL|FAILED|ERROR|✗|✕|×)[: ]\s*(\S+)"),
    re.compile(r"^\s*--- FAIL: (\S+)"),
    re.compile(r"^not ok \d+ (?:- )?(.+?)\s*$"),
    re.compile(r"^\s*● (.+?)\s*$"),
)


def labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    if not any(rx.match(l) for l in lines for rx in SUMMARY_RES):
        return None
    out: List[Optional[str]] = []
    for line in lines:
        if any(rx.match(line) for rx in SUMMARY_RES):
            out.append(None)
        elif any(rx.match(line) for rx in _GT_PASS_RES) and not FAIL_RE.search(line):
            out.append("passing lines")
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
    return runner_anchors(lines, labels(lines), FAILED_ID_RES, SUMMARY_RES)
