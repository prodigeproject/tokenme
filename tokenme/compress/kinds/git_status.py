"""Kind: git status (long format). Only the `(use "git ...")` hint lines are
elided; branch, state and every entry line stay verbatim."""
from __future__ import annotations

import re

from ..gates import Plan, candidate_from_plan, nothing

KIND = "git_status"

_GS_LINE_RES = (
    re.compile(r"^On branch \S+$"), re.compile(r"^HEAD detached (?:at|from) \S+$"),
    re.compile(r"^Not currently on any branch\.$"), re.compile(r"^Your branch .*$"),
    re.compile(r"^and have \d+ and \d+ different commits each, respectively\.$"),
    re.compile(r"^(?:Changes to be committed|Changes not staged for commit|Untracked files|"
               r"Unmerged paths|Ignored files):$"),
    re.compile(r"^\t.+$"), re.compile(r"^\s+\(.*\)$"),
    re.compile(r"^(?:nothing to commit|nothing added to commit|no changes added to commit).*$"),
    re.compile(r"^(?:You have unmerged paths\.|All conflicts fixed but you are still merging\.)$"),
    re.compile(r"^You are (?:currently|in the middle of) .*$"),
    re.compile(r"^(?:interactive rebase in progress|Last commands? done|Next commands? to do|"
               r"No commands remaining|It took [\d.]+ seconds|may speed it up|"
               r"Initial commit|No commits yet).*$"),
    re.compile(r"^   \S+ [0-9a-f]{7,} .*$"), re.compile(r"^\s*$"),
    re.compile(r"^.*'(?:status -uno|git help status)'.*$"),
)
_GS_HINT_RE = re.compile(r"^\s+\((?:use \"git |commit or discard|fix conflicts|all conflicts fixed|"
                         r"see more in|use 'git )")
_GS_ENTRY_RE = re.compile(r"^\t(?:(?:modified|new file|deleted|renamed|copied|typechange|both modified|"
                          r"both added|both deleted|deleted by us|deleted by them|added by us|"
                          r"added by them|unmerged):\s+)?(.+?)(?: \((?:new commits|modified content|"
                          r"untracked content)[^)]*\))?$")


def compress(ctx):
    lines = ctx.lines
    first = next((l for l in lines if l.strip()), "")
    if not re.match(r"^(?:On branch |HEAD detached |Not currently on any branch|interactive rebase|"
                    r"You are currently )", first):
        return None
    for l in lines:
        if not any(rx.match(l) for rx in _GS_LINE_RES):
            return None
    plan = Plan(len(lines))
    hints = [i for i, l in enumerate(lines) if _GS_HINT_RE.match(l)]
    hint_set = set(hints)
    for i in range(len(lines)):
        if i not in hint_set:
            plan.keep(i)
    if len(hints) < 2:
        return nothing(KIND)
    plan.elide(hints, "git hint lines", at_end=True)
    return candidate_from_plan(ctx, plan, KIND)


def anchors(lines, cmd=None):
    acc: dict = {}
    for l in lines:
        if _GS_ENTRY_RE.match(l):
            acc.setdefault("changed_path", []).append(l)
        elif l.strip() and not _GS_HINT_RE.match(l):
            acc.setdefault("status_line", []).append(l)
    return acc
