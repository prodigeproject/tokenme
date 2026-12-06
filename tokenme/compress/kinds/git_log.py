"""Kind: git log (default, medium, full and fuller formats). Every commit,
header and subject line stays verbatim, and so does every --stat line (the
changed paths and the summary); long message bodies are elided, except
lines carrying a hex id, file:line or a python frame.
Other formats (--oneline, -p) are left alone."""
from __future__ import annotations

import re
from typing import List, Optional, Sequence, Tuple

from ..gates import Plan, candidate_from_plan, runs, worth_eliding
from ..patterns import FILELINE_RE, HEX_RE, PYFRAME_RE, token_anchors

KIND = "git_log"

_GL_COMMIT_RE = re.compile(r"^commit ([0-9a-f]{7,64})(?: \(.*\))?$")
HEADER_RE = re.compile(r"^(?:Merge|Author|AuthorDate|Commit|CommitDate|Date|Reflog|Reflog message):\s")
_GL_GPG_RE = re.compile(r"^(?:gpg: |Primary key fingerprint: |Good \"git\" signature|"
                        r"No signature|Bad signature)")
_GL_STAT_FILE_RE = re.compile(r"^ \S.*\|\s+(?:\d+(?: [+-]+)?|Bin(?: \d+ -> \d+ bytes)?)\s*$")
_GL_STAT_SUM_RE = re.compile(r"^ \d+ files? changed(?:, \d+ insertions?\(\+\))?(?:, \d+ deletions?\(-\))?$")
_GL_NOTES_RE = re.compile(r"^Notes(?: \([^)]*\))?:$")


def parse(lines: Sequence[str]) -> Optional[List[Tuple[int, int]]]:
    """Validate the whole input and return [(start, end_exclusive)] per commit."""
    starts = [i for i, l in enumerate(lines) if _GL_COMMIT_RE.match(l)]
    if not starts:
        return None
    if any(l.strip() for l in lines[:starts[0]]):
        return None
    commits = []
    bounds = starts + [len(lines)]
    for a, b in zip(bounds, bounds[1:]):
        i = a + 1
        while i < b and (HEADER_RE.match(lines[i]) or _GL_GPG_RE.match(lines[i])):
            i += 1
        for l in lines[i:b]:
            if l == "" or l.startswith("    ") or _GL_STAT_FILE_RE.match(l) or _GL_STAT_SUM_RE.match(l) \
                    or _GL_NOTES_RE.match(l):
                continue
            return None
        commits.append((a, b))
    return commits


def _anchor_bearing(line: str) -> bool:
    return bool(HEX_RE.search(line) or FILELINE_RE.search(line) or PYFRAME_RE.search(line))


def compress(ctx):
    lines = ctx.lines
    commits = parse(lines)
    if commits is None:
        return None
    plan = Plan(len(lines))
    for i in range(commits[0][0]):
        plan.keep(i)
    for a, b in commits:
        i = a
        plan.keep(i)
        i += 1
        while i < b and (HEADER_RE.match(lines[i]) or _GL_GPG_RE.match(lines[i])):
            plan.keep(i)
            i += 1
        while i < b and lines[i] == "":
            plan.keep(i)
            i += 1
        if i < b and lines[i].startswith("    "):
            plan.keep(i)  # subject
            i += 1
        end = b
        tail_keep: List[int] = []
        if end - 1 >= i and lines[end - 1] == "" and end < len(lines):
            tail_keep.append(end - 1)
            end -= 1
        drop: List[int] = []
        for j in range(i, end):
            l = lines[j]
            if (_GL_STAT_SUM_RE.match(l) or _GL_STAT_FILE_RE.match(l) or _anchor_bearing(l)
                    or _GL_NOTES_RE.match(l)):
                plan.keep(j)
            else:
                drop.append(j)
        for r in runs(drop):
            if len(r) >= 2 and worth_eliding(lines, r, "lines", "    "):
                plan.elide(r, "lines", indent="    ")
            else:
                for j in r:
                    plan.keep(j)
        for j in tail_keep:
            plan.keep(j)
    return candidate_from_plan(ctx, plan, KIND)


def anchors(lines, cmd=None):
    acc: dict = {}
    for a, b in parse(lines) or []:
        j = a
        while j < b and (j == a or HEADER_RE.match(lines[j])):
            acc.setdefault("header_line", []).append(lines[j])
            j += 1
        subj = next((lines[k] for k in range(j, b) if lines[k].strip()), None)
        if subj is not None and subj.startswith("    "):
            acc.setdefault("subject_line", []).append(subj)
    for l in lines:
        if _GL_STAT_SUM_RE.match(l):
            acc.setdefault("summary_line", []).append(l)
        elif _GL_STAT_FILE_RE.match(l):
            acc.setdefault("stat_line", []).append(l)
        token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    return acc
