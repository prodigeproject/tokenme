"""Coexistence with other tool-output transformers (P2-4).

When another product already rewrote a shell command or its output, TokenMe
must not transform it a second time. A command whose first real program is
`rtk` or `squeez` (a PreToolUse rewrite such as `git log` -> `rtk git log`),
or an output that carries a foreign header, is a foreign transform: the hook
records 'skipped_foreign_transform' in the event metadata and leaves the
output alone. TokenMe itself only records today (no substitution yet), so
this pins the rule before any transform ships (P3-5).

The prefixes and the header pattern are observed behaviour of those tools,
written here from scratch; no code or text of theirs is used. Stdlib only.
"""
from __future__ import annotations

import re

FOREIGN_PROGRAMS = ("rtk", "squeez")
# squeez prints a '# squeez [...]' header line on output it rewrote.
FOREIGN_OUTPUT_MARKERS = (re.compile(r"(?m)^# squeez \S"),)
SHELL_TOOLS = ("Bash", "shell", "local_shell", "exec_command")


def foreign_command(command) -> str | None:
    """'command:<program>' when a segment's first real program is foreign."""
    if not isinstance(command, str) or not command.strip():
        return None
    from tokenme import cmdline
    for _op, text in cmdline.split_operators(command):
        words = cmdline.argv(text)
        while words and "=" in words[0] and words[0].split("=", 1)[0].isidentifier():
            words = words[1:]           # VAR=value prefixes
        if not words:
            continue
        prog = cmdline.prog_name(words[0])
        if prog in cmdline.NOISE_PROGRAMS:
            continue                    # cd x && rtk git log
        return "command:" + prog if prog in FOREIGN_PROGRAMS else None
    return None


def foreign_output(text) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    for rx in FOREIGN_OUTPUT_MARKERS:
        if rx.search(text[:4096]):
            return "output:squeez"
    return None


def foreign_transform(payload, text: str = "") -> str | None:
    """Why TokenMe must not transform this shell result, or None."""
    if not isinstance(payload, dict):
        return None
    tool = payload.get("tool_name") or payload.get("tool")
    if tool not in SHELL_TOOLS:
        return None
    tin = payload.get("tool_input")
    command = tin.get("command") if isinstance(tin, dict) else None
    if isinstance(command, list):       # Codex: argv list
        command = " ".join(str(c) for c in command)
    return foreign_command(command) or foreign_output(text)
