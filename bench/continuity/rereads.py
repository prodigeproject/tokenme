"""Redundant post-compaction re-reads in a Claude Code transcript (P3-7, exploratory).

A re-read is a Read tool call, or a Bash `cat` / `Get-Content` / `type` /
`gc` of one file, made after a compaction boundary, of a file that was
already read before that boundary and not changed since: no Edit, Write,
MultiEdit or NotebookEdit of that path between the last earlier read and
the re-read. Only the first re-read of a file per compaction counts.
Changes made through Bash (sed -i, a generator, git checkout) are not
seen, so a re-read after such a change is still counted: an upper bound.

    python bench/continuity/rereads.py SESSION.jsonl [...]   # JSON per file

The P3-7 gate is exploratory this cycle: 6 dev long tasks x k=3, arms
cc_normal vs cc_continuity, reported in docs/DECISIONS.md whatever the
result. No live session has run; nothing here calls a host.
"""
from __future__ import annotations

import json
import re
import shlex
import sys

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_READ_CMD = re.compile(r"^(?:cat|Get-Content|gc|type)$", re.IGNORECASE)


def _norm(path: str, cwd: str | None) -> str:
    p = path.strip().strip("'\"").replace("\\", "/")
    if cwd and not (p.startswith("/") or re.match(r"^[A-Za-z]:/", p)):
        p = cwd.replace("\\", "/").rstrip("/") + "/" + p
    return p.lower() if re.match(r"^[A-Za-z]:/", p) else p


def bash_read_target(command: str) -> str | None:
    """The single file a plain `cat FILE` style command reads, else None."""
    if not isinstance(command, str) or any(c in command for c in "|;&><`$("):
        return None
    try:
        parts = shlex.split(command, posix=True)
    except ValueError:
        return None
    if len(parts) < 2 or not _READ_CMD.match(parts[0]):
        return None
    args = [a for a in parts[1:] if not a.startswith("-")]   # -n, -Path, -Raw
    return args[0] if len(args) == 1 else None


def tool_calls(lines):
    """Yield ('boundary', None, None) or (tool name, input, cwd) in order."""
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("isSidechain"):
            continue
        if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
            yield "boundary", None, None
            continue
        msg = e.get("message")
        if e.get("type") != "assistant" or not isinstance(msg, dict):
            continue
        for b in msg.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use" \
                    and isinstance(b.get("input"), dict):
                yield b.get("name"), b["input"], e.get("cwd")


def rereads(lines) -> dict:
    """{'compactions', 'reads_after', 'redundant', 'files'} for one transcript."""
    read_at: dict = {}       # path -> index of the last read
    edit_at: dict = {}       # path -> index of the last edit
    boundary = None          # index of the last compaction boundary
    counted: set = set()
    out = {"compactions": 0, "reads_after": 0, "redundant": 0, "files": []}
    for i, (name, inp, cwd) in enumerate(tool_calls(lines)):
        if name == "boundary":
            boundary, counted = i, set()
            out["compactions"] += 1
            continue
        path = None
        if name in EDIT_TOOLS:
            p = inp.get("file_path") or inp.get("notebook_path")
            if isinstance(p, str):
                edit_at[_norm(p, cwd)] = i
            continue
        if name == "Read" and isinstance(inp.get("file_path"), str):
            path = _norm(inp["file_path"], cwd)
        elif name == "Bash":
            t = bash_read_target(inp.get("command"))
            path = _norm(t, cwd) if t else None
        if path is None:
            continue
        if boundary is not None and i > boundary:
            out["reads_after"] += 1
            last = read_at.get(path)
            if (last is not None and last < boundary and path not in counted
                    and edit_at.get(path, -1) < last):
                out["redundant"] += 1
                out["files"].append(path)
                counted.add(path)
        read_at[path] = i
    return out


def main(argv) -> int:
    if not argv:
        print(__doc__.strip().splitlines()[0])
        return 2
    for path in argv:
        with open(path, encoding="utf-8", errors="replace") as f:
            print(json.dumps({"transcript": path, **rereads(f)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
