"""Shell command-line parsing for the masked-exit detector (P1-1).

Ported from TokenMe's own clean-room compressor prototype
(bench/_cleanroom/proto/tokenme_compress.py: _split_operators, _argv,
_prog_name and the `masked` rule of parse_command); no third-party code.

A command's exit status is *masked* when the status the host sees may not be
the main command's: `pytest -v || true`, `pytest -v | tail -5` (no
pipefail), `pytest; echo done`, `set +e`. The host routes on exit status
(hostcaps.FAILURE_EVENT for non-zero), so a failing test run behind a mask
arrives as a successful PostToolUse payload. Stdlib only.
"""
from __future__ import annotations

import re
import shlex

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Programs that never decide the format or status of interest.
NOISE_PROGRAMS = frozenset({
    "cd", "pushd", "popd", "export", "set", "source", ".", "true", ":", "echo",
    "printf", "sleep", "exit", "unset", "alias", "clear", "ulimit", "shopt",
    "trap", "wait", "setopt", "local", "declare", "typeset", "mkdir", "rm",
    "touch"})
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_REDIR_DUP_RE = re.compile(r"^(?:\d*|&)(?:>>?|<)&(?:\d+|-)$")
_REDIR_OP_RE = re.compile(r"^(?:\d*|&)(?:>>?|>\||<|<<<?)$")
_REDIR_ATTACHED_RE = re.compile(r"^(?:\d*|&)(?:>>?|>\||<)(?!&)\S+$")
_WIN_BACKSLASH_RE = re.compile(r"\\(?=[^\s\"'\\$`\n])")


def split_operators(cmd: str) -> list:
    """Split on unquoted shell control operators -> [(op_before, text)]."""
    parts: list = []
    buf: list = []
    state = {"op": ""}
    quote = None
    depth = 0
    i, n = 0, len(cmd)

    def flush(next_op: str) -> None:
        parts.append((state["op"], "".join(buf).strip()))
        del buf[:]
        state["op"] = next_op

    while i < n:
        c = cmd[i]
        if quote:
            buf.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                buf.append(cmd[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ("'", '"', "`"):
            quote = c
            buf.append(c)
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        if c == "$" and i + 1 < n and cmd[i + 1] == "(":
            depth += 1
            buf.append("$(")
            i += 2
            continue
        if depth:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            buf.append(c)
            i += 1
            continue
        two = cmd[i:i + 2]
        if two in ("&&", "||", "|&"):
            flush(two)
            i += 2
            continue
        if c in "|;\n":
            flush(c)
            i += 1
            continue
        if c == "&":
            prev = cmd[i - 1] if i else ""
            nxt = cmd[i + 1] if i + 1 < n else ""
            if prev in "<>" or nxt == ">":
                buf.append(c)
                i += 1
                continue
            flush("&")
            i += 1
            continue
        buf.append(c)
        i += 1
    flush("")
    return [(o, t) for o, t in parts if t or o]


def argv(text: str) -> list:
    """shlex tokens of one simple command, redirections removed."""
    # Windows paths (C:\x\y.exe) survive POSIX shlex: a backslash that does
    # not escape a shell-special character is kept literally.
    text = _WIN_BACKSLASH_RE.sub(r"\\\\", text)
    try:
        toks = shlex.split(text, posix=True)
    except ValueError:
        toks = text.split()
    out: list = []
    skip = False
    for t in toks:
        if skip:
            skip = False
            continue
        if _REDIR_DUP_RE.match(t):
            continue
        if _REDIR_OP_RE.match(t):
            skip = True
            continue
        if _REDIR_ATTACHED_RE.match(t):
            continue
        out.append(t)
    return out


def prog_name(tok: str) -> str:
    base = re.split(r"[\\/]", tok)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    if re.match(r"^python(?:\d+(?:\.\d+)?)?w?$", base) or base == "py":
        return "python"
    return base


def _first_program(words: list) -> str:
    for w in words:
        if not _ENV_ASSIGN_RE.match(w):
            return prog_name(w)
    return ""


# Shell grammar the detector does not model; a segment that opens with one
# of these is treated as masked (fail closed): subshells, groups, command
# substitution, negation and compound commands.
_OPAQUE_PREFIXES = ("(", "{", "$(", "`", "!")
_SHELL_KEYWORDS = frozenset({
    "if", "then", "else", "elif", "fi", "while", "until", "for", "do", "done",
    "case", "esac", "select", "function", "coproc", "[["})
_MASKING_OPS = ("||", ";", "&", "\n")


def masked_exit(command, _depth: int = 0) -> bool:
    """True when the exit status may not be the main command's.

    The status the host sees is the last segment's. It is masked when any
    segment that runs a real program (not echo, cd, set, ...) is followed by
    a later `||`, `;`, `&` or newline, when such a segment is a pipeline
    without `set -o pipefail`, or after `set +e`. Subshells, groups, command
    substitution, `!`, compound commands (if/while/...), unbalanced quotes
    and empty commands count as masked (fail closed).
    """
    command = command if isinstance(command, str) else ""
    if not command.strip():
        return True
    segments: list = []          # [(op, [argv, ...]), ...]
    pipefail = set_plus_e = False
    for op, text in split_operators(command):
        if text.lstrip().startswith(_OPAQUE_PREFIXES):
            return True
        try:
            shlex.split(_WIN_BACKSLASH_RE.sub(r"\\\\", text), posix=True)
        except ValueError:
            return True
        words = argv(text)
        if words and words[0] in _SHELL_KEYWORDS:
            return True
        if words[:2] == ["set", "-o"] and "pipefail" in words:
            pipefail = True
        if words and words[0] == "set" and any(
                a.startswith("+") and "e" in a for a in words[1:]):
            set_plus_e = True
        if op in ("|", "|&") and segments:
            segments[-1][1].append(words)
        else:
            segments.append((op, [words]))

    def real(idx: int) -> bool:
        stages = segments[idx][1]
        prog = _first_program(stages[0]) if stages and stages[0] else ""
        return bool(prog) and prog not in NOISE_PROGRAMS

    progs = [i for i in range(len(segments)) if real(i)]
    if not progs:
        return True
    masked = set_plus_e
    if any(op in _MASKING_OPS for op, _ in segments[progs[0] + 1:]):
        masked = True
    if not pipefail and any(len(segments[i][1]) > 1 for i in progs):
        masked = True
    stages = [s for s in segments[progs[-1]][1] if s]
    words = [w for w in stages[0] if not _ENV_ASSIGN_RE.match(w)] if stages else []
    if (len(stages) == 1 and len(words) >= 3 and prog_name(words[0]) in _SHELLS
            and words[1] in ("-c", "-lc", "-ic", "-ec") and _depth < 4):
        masked = masked or masked_exit(words[2], _depth + 1)
    return masked
