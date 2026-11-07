"""Shared line patterns and anchor helpers for the compressor kinds (P3-2).

Ported from TokenMe's own clean-room prototype
(bench/_cleanroom/proto/tokenme_compress.py); no third-party code or text.
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
FILELINE_RE = re.compile(
    r"(?<![\w.\\/-])((?:[A-Za-z]:[\\/])?(?:[\w.@+~-]+[\\/])*[\w@+~-][\w.@+~-]*\.[A-Za-z][A-Za-z0-9]{0,9})"
    r":(\d+)(?::(\d+))?(?!\d)")
PYFRAME_RE = re.compile(r'File "([^"\n]+)", line (\d+)')
HEX_RE = re.compile(
    r"(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,64}(?![0-9A-Za-z])"
    r"|(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9A-F]*[A-F])(?=[0-9A-F]*[0-9])[0-9A-F]{7,64}(?![0-9A-Za-z])")
FAIL_RE = re.compile(
    r"(?i)\b(?:error|errors|err|failed|failure|failures|fail|fatal|panic|panicked|exception|"
    r"traceback|abort|aborted|segmentation fault|core dumped|critical|crit|severe|emerg|alert)\b")
EXC_RE = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception|Exit)\b|^E\s{2,}\S|\bpanicked at\b")
WARN_RE = re.compile(r"(?i)\b(?:warn|warning|warnings|deprecated|deprecation)\b")


def norm_line(line: str) -> str:
    """Display normalisation for line kinds: drop ANSI escapes and CR overwrites."""
    if "\x1b" in line:
        line = ANSI_RE.sub("", line)
    if "\r" in line:
        line = line.rstrip("\r")
        if "\r" in line:
            line = line.rsplit("\r", 1)[-1]
    return line


def uniq(items) -> List[str]:
    return list(dict.fromkeys(items))


def is_error_line(line: str) -> bool:
    return bool(FAIL_RE.search(line) or EXC_RE.search(line))


def is_warn_line(line: str) -> bool:
    return bool(WARN_RE.search(line))


def token_anchors(line: str, classes: Sequence[str], acc: Dict[str, List[str]]) -> None:
    if "fileline" in classes:
        for m in FILELINE_RE.finditer(line):
            acc.setdefault("fileline", []).append(m.group(0))
    if "pyframe" in classes:
        for m in PYFRAME_RE.finditer(line):
            acc.setdefault("pyframe", []).append("%s:%s" % (m.group(1), m.group(2)))
    if "hexid" in classes:
        for m in HEX_RE.finditer(line):
            acc.setdefault("hexid", []).append(m.group(0))


def runner_anchors(lines: Sequence[str], labels: Optional[Sequence[Optional[str]]],
                 fail_res: Sequence, summary_res: Sequence,
                 extra_summary=None) -> Dict[str, List[str]]:
    """Must-keep anchors of a test-runner output: error lines, summary lines,
    failing test ids, file:line, python frames and hex ids. Lines a kind
    labels as noise (pass lines, build lines) are not anchors."""
    acc: Dict[str, List[str]] = {}
    noise = [lab is not None for lab in labels] if labels else [False] * len(lines)
    for k, l in enumerate(lines):
        if noise[k]:
            continue
        if is_error_line(l):
            acc.setdefault("error_line", []).append(l)
        if any(rx.match(l) for rx in summary_res) or (extra_summary is not None and extra_summary(l)):
            acc.setdefault("summary_line", []).append(l)
        for rx in fail_res:
            m = rx.match(l)
            if m:
                acc.setdefault("failing_test", []).append(m.group(1))
        token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    return acc
