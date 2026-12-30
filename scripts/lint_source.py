"""Source lint for TokenMe (P0-1, TM-09, TM-30).

Four checks, all stdlib:
  L001  Python files must parse with ast.parse(feature_version=(3, 8)).
  L002  No UTF-8 byte-order mark in any text file.
  L003  No mojibake (UTF-8 text decoded as cp1252 and re-encoded, e.g. the
        sequences for a doubly-encoded arrow or em dash) and no U+FFFD.
        L005 is reported instead when a file is not valid UTF-8.
  L004  In tests/, bench/ and scripts/, no subprocess call whose argv[0] is a
        literal `python`, `python3` or `py`: they resolve to whatever the host
        has (a Store stub, a temp-dir install). Use sys.executable.

Usage:
  python scripts/lint_source.py [PATH ...]

With no PATH the repository is scanned (fixtures, virtualenvs, caches and
recorded benchmark runs are skipped). Explicit PATHs are always linted and
L004 applies to them too. Exit codes: 0 clean, 1 findings, 2 usage error.
Python 3.8+.
"""
from __future__ import annotations

import ast
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TEXT_EXT = {".py", ".md", ".json", ".jsonl", ".toml", ".txt", ".sh", ".ps1",
            ".cmd", ".bat", ".yml", ".yaml", ".cfg", ".ini", ".csv"}
TEXT_NAMES = {"tokenme", ".gitattributes", ".gitignore", "LICENSE"}
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".mypy_cache",
             ".pytest_cache", "node_modules", "build", "dist", ".tox",
             ".eggs"}
# Relative (posix) prefixes skipped in a repo scan: deliberate bad bytes,
# the frozen clean-room prototype, the hashed quality-guard dev corpus
# (sample code diffs), and recorded benchmark data (model output
# and captured tool output are evidence and are kept byte-for-byte).
SKIP_PREFIXES = ("tests/fixtures/", "bench/_cleanroom/", "bench/quality/dev/",
                 "benchmark/provider_total/runs", "benchmark/audit_10_case/runs",
                 "benchmark/audit_10_case/analyzer_verify.out.txt",
                 "benchmark/bench_inputs/", "benchmark/bench_outputs/",
                 "benchmark/independent_codex/runs")
SPAWN_SCOPE = ("tests/", "bench/", "scripts/")

# cp1252 mojibake of common UTF-8 lead bytes: E2 80 xx (dashes, quotes),
# E2 86 xx (arrows), E2 94/95 xx (box drawing), C3 xx / C2 xx (Latin-1),
# and the BOM itself decoded as text.
_MOJIBAKE = re.compile(
    "\u00e2\u20ac[\u0080-\u00ff\u0152-\u0178\u02c6-\u02dc\u2013-\u203a\u20ac\u2122]"
    "|\u00e2\u2020[\u0080-\u00ff\u2018-\u2122]"
    "|\u00e2\u201d[\u0080-\u00ff\u20ac\u2018-\u2122]"
    "|\u00c3[\u0080-\u00bf\u0152-\u0178\u2013-\u203a\u20ac\u2122]"
    "|\u00c2[\u00a0-\u00bf]"
    "|\u00ef\u00bb\u00bf"
    "|\ufffd")
_PY_NAMES = re.compile(r"(?i)^(python|python3|py)(\d+(\.\d+)?)?(\.exe)?$")
_SPAWN_FUNCS = {"run", "Popen", "call", "check_call", "check_output",
                "getoutput", "getstatusoutput", "system", "popen",
                "create_subprocess_exec", "create_subprocess_shell",
                "spawnl", "spawnlp", "spawnv", "spawnvp", "execv", "execvp",
                "execl", "execlp"}


def _rel(path):
    try:
        rel = os.path.relpath(path, ROOT)
    except ValueError:      # other drive on Windows
        return path.replace("\\", "/")
    return rel.replace("\\", "/")


def _is_text(path):
    base = os.path.basename(path)
    return base in TEXT_NAMES or os.path.splitext(base)[1].lower() in TEXT_EXT


def iter_repo_files(root=ROOT):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                             and not d.endswith(".egg-info"))
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = _rel(path)
            if any(rel.startswith(p) for p in SKIP_PREFIXES):
                continue
            if _is_text(path):
                yield path


def _argv0(node):
    """The literal program name a spawn call starts, or None."""
    if not node.args:
        for kw in node.keywords:
            if kw.arg == "args":
                return _argv0_value(kw.value)
        return None
    return _argv0_value(node.args[0])


def _argv0_value(arg):
    if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
        first = arg.elts[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
        return None
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        parts = arg.value.strip().split()
        return parts[0] if parts else None
    return None


def check_spawns(tree, rel):
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else (
            func.id if isinstance(func, ast.Name) else None)
        if name not in _SPAWN_FUNCS:
            continue
        prog = _argv0(node)
        if prog and _PY_NAMES.match(os.path.basename(prog.strip("\"'"))):
            out.append((rel, node.lineno, "L004",
                        "subprocess argv[0] is the bare interpreter name %r; "
                        "use sys.executable" % prog))
    return out


def lint_file(path, spawn_check=None):
    """[(relpath, line, code, message)] for one file."""
    rel = _rel(path)
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return [(rel, 0, "L000", "cannot read: %s" % exc)]
    out = []
    if data.startswith(b"\xef\xbb\xbf"):
        out.append((rel, 1, "L002", "UTF-8 byte-order mark"))
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = data[:exc.start].count(b"\n") + 1
        return out + [(rel, line, "L005", "not valid UTF-8 (%s)" % exc.reason)]
    for i, line in enumerate(text.splitlines(), 1):
        m = _MOJIBAKE.search(line)
        if m:
            out.append((rel, i, "L003", "mojibake sequence %s"
                        % ascii(m.group(0))))
    if path.endswith(".py"):
        try:
            tree = ast.parse(text, filename=rel, feature_version=(3, 8))
        except SyntaxError as exc:
            out.append((rel, exc.lineno or 0, "L001",
                        "not valid Python 3.8 syntax: %s" % exc.msg))
            return out
        if spawn_check is None:
            spawn_check = any(rel.startswith(p) for p in SPAWN_SCOPE)
        if spawn_check:
            out.extend(check_spawns(tree, rel))
    return out


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(__doc__)
        return 0
    if any(a.startswith("-") for a in args):
        print("lint_source: error: unknown option (see --help)", file=sys.stderr)
        return 2
    findings = []
    if args:
        for p in args:
            if os.path.isdir(p):
                files = [f for f in iter_repo_files(p)]
            elif os.path.isfile(p):
                files = [p]
            else:
                print("lint_source: error: %s: no such file" % p, file=sys.stderr)
                return 2
            for f in files:
                findings.extend(lint_file(f, spawn_check=True))
    else:
        for f in iter_repo_files():
            findings.extend(lint_file(f))
    for rel, line, code, msg in findings:
        print("%s:%d: %s %s" % (rel, line, code, msg))
    print("lint_source: %d finding(s)" % len(findings), file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
