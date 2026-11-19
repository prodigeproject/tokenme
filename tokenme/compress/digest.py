"""Digest level: the default, recall-backed summaries (P3-2 follow-up).

The "safe" level only elides lines it can prove are noise, and keeps every
remaining line verbatim. The "digest" level, the default, rewrites a
recognised output into a compact summary instead:

* git log    one line per commit: hash (12 hex), date, author, subject,
             stat totals and every changed path (no stat bars, no bodies);
* grep / rg  matches grouped per file, the line text de-indented and cut;
* ls -l      names and sizes per directory (no modes, owners or dates);
* pytest     failing tests, their `>` and `E` lines, file:line and the
             summary (no session header, pass lines or source context);
* cargo test failures, panics and `test result:` lines;
* git diff   per-file +/- lines and hunk headers (no context, no index
             lines). The digest is not a patch `git apply` accepts.

Everything a digest drops is recoverable byte-exactly with
`tokenme recall <id>`, so a digest is always lossy and is only emitted when
the raw bytes were stored. Each digest kind has its own facts extractor,
written separately from its renderer: the facts are re-extracted from raw
and every one must appear in the digest, or the raw output is shown.

It is the default level. compress(..., level="safe") or
TOKENME_COMPRESS_LEVEL=safe selects the safe level instead. Where the safe
rendering is shorter, compress() returns it. No saving is claimed for
either level: both have only been measured on development captures and
exploratory head-to-heads (benchmark/compress_dev/DIGEST.md,
benchmark/h2h_claude/REPORT.md). The Claude Code compress hook stays off
until the P3-4 offline gate passes.
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .kinds import cargo_test, git_diff, git_log, grep, pytest
from .patterns import FILELINE_RE

LEVEL_ENV = "TOKENME_COMPRESS_LEVEL"
LEVELS = ("safe", "digest")
HASH_CHARS = 12
GREP_TEXT_CHARS = 80
GREP_TEXT_PER_FILE = 8


DEFAULT_LEVEL = "digest"


def level(value: Optional[str] = None) -> str:
    """The compression level: *value*, else TOKENME_COMPRESS_LEVEL, else the
    default (digest). An unknown value means the default."""
    v = (value if value is not None else os.environ.get(LEVEL_ENV, "")).strip().lower()
    return v if v in LEVELS else DEFAULT_LEVEL


def header(n_lines: int, kind: str) -> str:
    """First line of every digest. It is a marker line ('[tokenme: N ...]'),
    so the output is never compressed twice."""
    return "[tokenme: %d lines digested as %s; recall below restores them]" % (n_lines, kind)


# --------------------------------------------------------------------------
# git log
# --------------------------------------------------------------------------

_COMMIT_RE = re.compile(r"^commit ([0-9a-f]{7,64})( \(.*\))?$")
_AUTHOR_RE = re.compile(r"^Author:\s+(.*?)\s*(?:<[^>]*>)?\s*$")
_DATE_RE = re.compile(r"^(?:Date|AuthorDate):\s+(.*\S)\s*$")
_GITDATE_RE = re.compile(r"^\w{3} (\w{3}) +(\d{1,2}) [\d:]{8} (\d{4})")
_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
                                       "Sep", "Oct", "Nov", "Dec"), 1)}
_STAT_FILE_RE = re.compile(r"^ (\S.*?)\s+\|\s+(?:\d+(?: [+-]+)?|Bin.*)\s*$")
_STAT_SUM_RE = re.compile(r"^ (\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?$")


def _short_date(value: str) -> str:
    m = _GITDATE_RE.match(value)
    if m and m.group(1) in _MONTHS:
        return "%s-%02d-%02d" % (m.group(3), _MONTHS[m.group(1)], int(m.group(2)))
    return value


def _stat_text(m) -> str:
    return "%s files +%s -%s" % (m.group(1), m.group(2) or "0", m.group(3) or "0")


def _render_git_log(lines: Sequence[str]) -> Optional[str]:
    commits = git_log.parse(lines)
    if commits is None:
        return None
    out: List[str] = []
    for a, b in commits:
        m = _COMMIT_RE.match(lines[a])
        author = date = subject = stat = ""
        merge = False
        paths: List[str] = []
        body: List[str] = []
        for j in range(a + 1, b):
            l = lines[j]
            am, dm = _AUTHOR_RE.match(l), _DATE_RE.match(l)
            if am and not author:
                author = am.group(1)
            elif dm and not date:
                date = _short_date(dm.group(1))
            elif l.startswith("Merge: "):
                merge = True
            elif l.startswith("    ") and not subject and l.strip():
                subject = l.strip()
            elif l.startswith("    ") and l.strip():
                if FILELINE_RE.search(l):
                    body.append("  " + l.strip())
            else:
                sm, fm = _STAT_SUM_RE.match(l), _STAT_FILE_RE.match(l)
                if sm:
                    stat = _stat_text(sm)
                elif fm:
                    paths.append(fm.group(1).strip())
        line = "%s%s %s %s%s | %s" % (m.group(1)[:HASH_CHARS], m.group(2) or "", date, author,
                                      " (merge)" if merge else "", subject)
        if stat:
            line += " [%s]" % stat
        out.append(line)
        if paths:
            # Every path: the changed-file list is what a reader of
            # `git log --stat` acts on, so none is dropped (only the bars).
            out.append("  " + ", ".join(paths))
        out.extend(body)
    return "\n".join(out)


def _facts_git_log(lines: Sequence[str]) -> List[str]:
    facts: List[str] = []
    for l in lines:
        m = _COMMIT_RE.match(l)
        if m:
            facts.append(m.group(1)[:HASH_CHARS])
            continue
        am = _AUTHOR_RE.match(l)
        if am:
            facts.append(am.group(1))
            continue
        sm = _STAT_SUM_RE.match(l)
        if sm:
            facts.append(_stat_text(sm))
            continue
        fm = _STAT_FILE_RE.match(l)
        if fm:
            facts.append(fm.group(1).strip())
    # Subjects: the first indented line after each commit's headers.
    commits = git_log.parse(lines) or []
    for a, b in commits:
        subj = next((lines[k].strip() for k in range(a + 1, b)
                     if lines[k].startswith("    ") and lines[k].strip()), None)
        if subj:
            facts.append(subj)
    return facts


# --------------------------------------------------------------------------
# grep / rg
# --------------------------------------------------------------------------

_NUM_RE = re.compile(r"^(\d+):(.*)$")


def _cut(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _render_grep(lines: Sequence[str], cmd) -> Optional[str]:
    parsed = grep.groups(lines, cmd)
    if parsed is None:
        return None
    grp, misc = parsed
    out: List[str] = []
    for path, items in grp.items():
        out.append(grep.header(path, len(items)))
        for _, rest in items[:GREP_TEXT_PER_FILE]:
            m = _NUM_RE.match(rest)
            out.append(("%s: %s" % (m.group(1), _cut(m.group(2), GREP_TEXT_CHARS))) if m
                       else _cut(rest, GREP_TEXT_CHARS))
        rest_items = items[GREP_TEXT_PER_FILE:]
        if rest_items:
            nums = [m.group(1) for m in (_NUM_RE.match(r) for _, r in rest_items) if m]
            if len(nums) == len(rest_items):
                out.append("also at lines: " + ", ".join(nums))
            else:
                out.append("+%d more" % len(rest_items))
    out.extend(lines[i] for i in misc)
    return "\n".join(out)


def _facts_grep(lines: Sequence[str], cmd) -> List[str]:
    parsed = grep.groups(lines, cmd)
    if parsed is None:
        return ["<unparsed>"]
    grp, misc = parsed
    facts = [grep.header(p, len(v)) for p, v in grp.items()]
    for items in grp.values():
        for k, (_, rest) in enumerate(items):
            m = _NUM_RE.match(rest)
            if m:
                facts.append(m.group(1) + (":" if k < GREP_TEXT_PER_FILE else ""))
    facts.extend(lines[i] for i in misc)
    return facts


# --------------------------------------------------------------------------
# ls -l
# --------------------------------------------------------------------------

_LS_ENTRY_RE = re.compile(
    r"^([-dlcbpsD])[rwxsStT-]{9}[.+@]?\s+\d+\s+\S+\s+\S+\s+(\d+|\d+,\s*\d+)\s+"
    r"(?:\w{3}\s+\d{1,2}\s+(?:\d{1,2}:\d{2}|\d{4})|\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?)\s(.+)$")
_LS_TOTAL_RE = re.compile(r"^total \d+$")
_LS_DIR_RE = re.compile(r"^(\S.*):$")


def _ls_blocks(lines: Sequence[str]):
    """[(dir header or None, [(type, size, name)])], or None if not ls -l."""
    blocks: List[Tuple[Optional[str], List[Tuple[str, str, str]]]] = []
    cur: Optional[Tuple[Optional[str], List[Tuple[str, str, str]]]] = None
    entries = 0
    for l in lines:
        if not l.strip() or _LS_TOTAL_RE.match(l):
            continue
        m = _LS_ENTRY_RE.match(l)
        if m:
            if cur is None:
                cur = (None, [])
                blocks.append(cur)
            cur[1].append((m.group(1), m.group(2), m.group(3)))
            entries += 1
            continue
        d = _LS_DIR_RE.match(l)
        if d:
            cur = (d.group(1), [])
            blocks.append(cur)
            continue
        return None
    return blocks if entries else None


def _render_ls(lines: Sequence[str]) -> Optional[str]:
    blocks = _ls_blocks(lines)
    if blocks is None:
        return None
    out: List[str] = []
    for head, entries in blocks:
        names = [e for e in entries if e[2] not in (".", "..")]
        dirs = [n for t, _, n in names if t == "d"]
        files = ["%s %s" % (n, s) for t, s, n in names if t != "d"]
        if head is not None:
            out.append("%s:" % head)
        if dirs:
            out.append("  dirs: " + ", ".join(d + "/" for d in dirs))
        if files:
            out.append("  files: " + ", ".join(files))
        if not dirs and not files:
            out.append("  (empty)")
    return "\n".join(out)


def _facts_ls(lines: Sequence[str]) -> List[str]:
    facts: List[str] = []
    for l in lines:
        m = _LS_ENTRY_RE.match(l)
        if m and m.group(3) not in (".", ".."):
            facts.append(m.group(3))
            if m.group(1) != "d":
                facts.append("%s %s" % (m.group(3), m.group(2)))
    return facts


# --------------------------------------------------------------------------
# pytest
# --------------------------------------------------------------------------

_PT_BANNER_RE = re.compile(r"^={3,}(?: (.*?) )?={3,}$")
_PT_TITLE_RE = re.compile(r"^_{2,} (\S.*?) _{2,}$")
_PT_PROGRESS_FAIL_RE = re.compile(r"^\S+::\S+.*? (?:FAILED|ERROR)\b")
_PT_SECTION_RE = re.compile(r"^-{3,} (.*?) -{3,}$")
_PT_KEEP_SECTIONS = ("failures", "errors", "short test summary info", "warnings summary")


def _render_pytest(lines: Sequence[str]) -> Optional[str]:
    labs = pytest.labels(lines)
    if labs is None:
        return None
    has_summary = any(l.startswith(("FAILED ", "ERROR ")) for l in lines)
    out: List[str] = []
    section = ""
    for i, l in enumerate(lines):
        bm = _PT_BANNER_RE.match(l)
        if bm:
            title = (bm.group(1) or "").strip()
            section = title.lower()
            if "test session starts" in section:
                continue
            out.append("== %s ==" % title if title else l)
            continue
        if section in _PT_KEEP_SECTIONS:
            if section == "short test summary info" or _PT_TITLE_RE.match(l) or _PT_SECTION_RE.match(l):
                out.append(l)
            elif l.startswith((">", "E ")) or l == "E" or FILELINE_RE.search(l):
                out.append(l)
            continue
        if labs[i] is not None:      # header, progress and PASSED lines
            continue
        if _PT_PROGRESS_FAIL_RE.match(l) and has_summary:
            continue                 # repeated in the short summary
        if l.strip():
            out.append(l)
    return "\n".join(out)


def _facts_pytest(lines: Sequence[str]) -> List[str]:
    facts: List[str] = []
    for l in lines:
        for rx in pytest.FAILED_ID_RES:
            m = rx.match(l)
            if m:
                facts.append(m.group(1))
        if l.startswith("E "):
            facts.append(l)
        for m in FILELINE_RE.finditer(l):
            if not l.startswith("    "):
                facts.append(m.group(0))
        bm = _PT_BANNER_RE.match(l)
        title = (bm.group(1) or "").strip() if bm else l
        if pytest._PT_COUNTS_RE.match(title):
            facts.append(title)
    return facts


# --------------------------------------------------------------------------
# cargo test
# --------------------------------------------------------------------------

_CARGO_RUNNING_BIN_RE = re.compile(r"^\s+Running (\S.*?)(?: \((?:target|\S*deps)[^)]*\))?$")
_CARGO_DROP_RE = re.compile(r"^\s+(?:Finished|Doc-tests) |^$")


def _render_cargo(lines: Sequence[str]) -> Optional[str]:
    labs = cargo_test.labels(lines)
    if labs is None:
        return None
    out: List[str] = []
    for i, l in enumerate(lines):
        if labs[i] is not None:
            continue
        m = _CARGO_RUNNING_BIN_RE.match(l)
        if m:
            out.append("Running " + m.group(1))
        elif not _CARGO_DROP_RE.match(l):
            out.append(l)
    return "\n".join(out)


def _facts_cargo(lines: Sequence[str]) -> List[str]:
    facts: List[str] = []
    for l in lines:
        if cargo_test.SUMMARY_RE.match(l) or "panicked at" in l or l.startswith("error"):
            facts.append(l)
        for rx in cargo_test.FAILED_ID_RES:
            m = rx.match(l)
            if m:
                facts.append(m.group(1))
    return facts


# --------------------------------------------------------------------------
# git diff
# --------------------------------------------------------------------------

_DIFF_PATH_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_DIFF_PLAIN_PATH_RE = re.compile(r"^\+\+\+ (?:b/)?(.+?)(?:\t.*)?$")


_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


def _diff_types(raw_lines: Sequence[str]) -> Optional[List[str]]:
    """Per-line types (pre, hdr, hunk, add, del, ctx, meta), or None.

    Unlike git_diff.parse() this does not require exact hunk counts: a
    digest is read, never applied, and its facts gate checks every +/- line."""
    types: List[str] = []
    seen_diff = in_hunk = False
    for l in raw_lines:
        l = l.rstrip("\r")
        if l.startswith("diff ") or (l.startswith("--- ") and not in_hunk):
            seen_diff, in_hunk = True, False
            types.append("hdr")
        elif not seen_diff:
            types.append("pre")
        elif _DIFF_HUNK_RE.match(l):
            in_hunk = True
            types.append("hunk")
        elif in_hunk and l.startswith("+"):
            types.append("add")
        elif in_hunk and l.startswith("-"):
            types.append("del")
        elif in_hunk and (l.startswith(" ") or l == ""):
            types.append("ctx")
        elif l.startswith("\\"):
            types.append("meta")
        elif any(rx.match(l) for rx in git_diff._DF_HEADER_RES):
            in_hunk = False
            types.append("hdr")
        else:
            return None
    if not seen_diff or "hunk" not in types:
        return None
    pre = [l for l, t in zip(raw_lines, types) if t == "pre"]
    if any(l.strip() for l in pre) and git_log.parse(pre) is None:
        return None
    return types


def _render_diff(raw_lines: Sequence[str]) -> Optional[str]:
    types = _diff_types(raw_lines)
    if types is None:
        return None
    out: List[str] = []
    cur: Optional[List[str]] = None
    adds = dels = 0
    path = None

    def flush():
        if cur is not None:
            out.append("%s (+%d -%d)" % (path, adds, dels))
            out.extend(cur)

    for l, t in zip(raw_lines, types):
        if t == "pre":
            continue
        m = _DIFF_PATH_RE.match(l.rstrip("\r"))
        if m:
            flush()
            cur, adds, dels, path = [], 0, 0, m.group(2)
            continue
        if cur is None:          # plain unified diff without a 'diff --git' line
            pm = _DIFF_PLAIN_PATH_RE.match(l) if l.startswith("+++ ") else None
            if pm:
                cur, adds, dels, path = [], 0, 0, pm.group(1)
            continue
        if t == "hdr":
            if l.startswith(("new file", "deleted file", "rename ", "Binary files", "similarity")):
                cur.append(l)
            continue
        if t == "hunk":
            cur.append(l.rstrip("\r"))
        elif t == "add":
            adds += 1
            cur.append(l)
        elif t == "del":
            dels += 1
            cur.append(l)
    flush()
    return "\n".join(out) if out else None


def _facts_diff(raw_lines: Sequence[str]) -> List[str]:
    facts: List[str] = []
    types = _diff_types(raw_lines) or []
    for l, t in zip(raw_lines, types):
        m = _DIFF_PATH_RE.match(l.rstrip("\r"))
        if m:
            facts.append(m.group(2))
        elif t in ("add", "del"):
            facts.append(l)
    return facts


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------

# kind -> (render(ctx) -> text|None, facts(ctx) -> [str], digest label)
_DIGESTS: Dict[str, Tuple[Callable, Callable, str]] = {
    "git_log": (lambda c: _render_git_log(c.lines), lambda c: _facts_git_log(c.lines), "git log"),
    "grep": (lambda c: _render_grep(c.lines, c.cmd), lambda c: _facts_grep(c.lines, c.cmd), "grep"),
    "listing": (lambda c: _render_ls(c.lines), lambda c: _facts_ls(c.lines), "ls -l"),
    "pytest": (lambda c: _render_pytest(c.lines), lambda c: _facts_pytest(c.lines), "pytest"),
    "cargo_test": (lambda c: _render_cargo(c.lines), lambda c: _facts_cargo(c.lines), "cargo test"),
    "git_diff": (lambda c: _render_diff(c.raw_lines), lambda c: _facts_diff(c.raw_lines), "git diff"),
}
KINDS = frozenset(_DIGESTS)


# Kinds digested only when the digest level is asked for explicitly
# (level="digest" or TOKENME_COMPRESS_LEVEL=digest), never by default: a
# git diff digest is not a patch `git apply` accepts, and it saves little.
EXPLICIT_ONLY = frozenset({"git_diff"})


def explicit(value: Optional[str] = None) -> bool:
    """True when *value* or TOKENME_COMPRESS_LEVEL names the digest level."""
    v = (value if value is not None else os.environ.get(LEVEL_ENV, "")).strip().lower()
    return v == "digest"


def applies(kind: str, cmd, explicit_level: bool = True) -> bool:
    """Whether *kind* has a digest. Listings only for `ls` (its -l format is
    then checked line by line). EXPLICIT_ONLY kinds need *explicit_level*."""
    if kind not in _DIGESTS:
        return False
    if kind in EXPLICIT_ONLY and not explicit_level:
        return False
    return kind != "listing" or getattr(cmd, "program", "") == "ls"


def digest(kind: str, ctx) -> Tuple[Optional[str], List[str]]:
    """(digest text without the recall footer, missing facts), or (None, [])
    when the input is not in the format. A non-empty missing list means the
    digest must not be used."""
    render, facts, label = _DIGESTS[kind]
    body = render(ctx)
    if body is None or not body.strip():
        return None, []
    missing = [f for f in facts(ctx) if f not in body]
    return header(len(ctx.lines), label) + "\n" + body, missing
