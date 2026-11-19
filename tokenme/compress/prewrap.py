"""Compress failing test output too: a PreToolUse rewrite to a wrapper.

Claude Code sends a failed Bash call on PostToolUseFailure, whose output no
hook can replace, so the PostToolUse compressor (P3-5) never sees the output
that matters most: failing pytest and cargo test runs. This module closes
that gap the way RTK and squeez do, at PreToolUse:

* ``split(command)``  a plain test run or compiler/linter check (pytest,
  cargo test, go test, jest, vitest, npm test, tsc, eslint, mypy, ruff ...:
  WRAP_KINDS and WRAP_PROGRAMS) with no shell syntax at all (no quotes, pipes,
  redirections, globs, substitutions, variables or env assignments), with
  only two optional wrappers Claude Code itself writes: a leading
  ``cd <dir> && `` (dir plain, or in quotes without $, ` or ") and a
  trailing `` 2>&1``. Anything else is left alone.
* ``rewrite(command, python, entry)``  the same command with the core behind
  the wrapper: ``<cd prefix>'<python>' -S '<entry.py>' run [--merge] --
  <core><2>&1>``. The prefix and suffix are kept byte for byte; with
  `` 2>&1`` the wrapper merges the core's stderr into its stdout before
  compressing, as the shell would have. The hook returns it as
  ``updatedInput`` with **no** ``permissionDecision``: Claude Code then
  checks its permission rules against the wrapped command, and the hook
  never approves anything. (Docs: "Claude Code evaluates permission rules ...
  against the input your hook returns".)
* ``run(argv)``  runs argv itself (stdin inherited), passes stderr through
  unchanged and live, compresses stdout with the exit code known (the default level),
  prints the result and returns the command's own exit code. Raw stays
  byte-exact in the recall store. Any doubt prints raw stdout: compress()
  never raises and fails closed.

Opt-in on top of the compress hook: TOKENME_COMPRESS=bash plus
TOKENME_COMPRESS_PRE=1, the host version check and the P3-4 offline gate.
Trade-offs: the command's stdout is shown when it ends, not streamed
(stderr still streams), and an allow rule written for `pytest` does not
match the wrapped command: `allow_rules()` gives the matching rules, which
`tokenme print-hooks --compress --compress-pre` prints.
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import os
import re
import sys
from typing import List, Optional, Sequence

# shutil and subprocess are imported inside _resolve() and run() only: the
# runtime import allowlist (tests/test_invariants.py, P0-6) names exactly
# those two functions as the reviewed exceptions.

ENV_PRE = "TOKENME_COMPRESS_PRE"
# Commands whose failing output matters most: test runs and compiler/linter
# diagnostics. Both the dispatch kind and the first program must match, so
# only real executables are wrapped (never a script path the wrapper could
# not start the way a shell would).
WRAP_KINDS = frozenset({"pytest", "cargo_test", "test_generic", "diagnostics"})
WRAP_PROGRAMS = frozenset({
    "pytest", "py.test", "python", "python3", "cargo", "go", "jest", "vitest", "mocha",
    "npm", "pnpm", "yarn", "bun", "npx", "uv", "poetry", "tsc", "vue-tsc", "eslint", "mypy",
    "dmypy", "pyright", "basedpyright", "ruff", "flake8", "pylint"})
RUN_MODE = "run"
# Only characters that mean nothing to a shell: no quotes, $, `, *, ?, [, ],
# {, }, ~, !, #, |, &, ;, <, >, (, ), backslash or newline.
_SAFE_RE = re.compile(r"^[A-Za-z0-9_./:=@%+,\- ]+$")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# what Claude Code wraps around a command: cd "<dir>" && <command> 2>&1
_FRAME_RE = re.compile(
    r"^(?P<pre>cd (?:\"[^\"$`\n]+\"|'[^'\n]+'|[A-Za-z0-9_./:\\-]+) && )?"
    r"(?P<core>[^\n]*?)(?P<post> 2>&1)?$")
MAX_COMMAND_CHARS = 1000


def split(command: str):
    """(prefix, core, suffix) when *command* is a wrappable test run, else None."""
    if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or "\n" in command:
        return None
    m = _FRAME_RE.match(command.strip())
    if m is None or not _core_ok(m.group("core")):
        return None
    return m.group("pre") or "", m.group("core"), m.group("post") or ""


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(ENV_PRE, "")).strip().lower() in ("1", "true", "yes", "on")


def wrappable(command: str) -> bool:
    """True for a test run split() accepts."""
    return split(command) is not None


def _core_ok(command: str) -> bool:
    """True for a shell-syntax-free pytest / cargo test command line."""
    if not command.strip() or not _SAFE_RE.match(command):
        return False
    argv = command.split()
    if _ENV_ASSIGN_RE.match(argv[0]) or "tokenme" in argv[0].lower():
        return False
    if argv[0] not in WRAP_PROGRAMS:
        return False
    from .dispatch import parse_command
    return parse_command(command).kind in WRAP_KINDS


def _bash_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def rewrite(command: str, python: str, entry: str) -> Optional[str]:
    """The wrapped command line for Claude Code's Bash tool, or None."""
    parts = split(command)
    if parts is None:
        return None
    pre, core, post = parts
    py, sc = python.replace("\\", "/"), entry.replace("\\", "/")
    merge = " --merge" if post else ""
    return "%s%s -S %s %s%s -- %s%s" % (pre, _bash_quote(py), _bash_quote(sc), RUN_MODE, merge,
                                        " ".join(core.split()), post)


def _resolve(argv: Sequence[str]) -> List[str]:
    import shutil
    exe = shutil.which(argv[0]) or argv[0]
    return [exe] + list(argv[1:])


def allow_rules(python: str, entry: str, cores: Sequence[str] = (
        "pytest", "python -m pytest", "cargo test", "npm test", "npx tsc", "npx eslint",
        "mypy", "ruff check")) -> List[str]:
    """Claude Code permission rules that allow the wrapped form of *cores*,
    each the exact prefix rewrite() produces, with and without --merge.
    print-hooks prints them; nothing writes them."""
    py, sc = _bash_quote(python.replace("\\", "/")), _bash_quote(entry.replace("\\", "/"))
    out = []
    for core in cores:
        for merge in ("", " --merge"):
            out.append("Bash(%s -S %s %s%s -- %s:*)" % (py, sc, RUN_MODE, merge, core))
    return out


def run(argv: Sequence[str], out=None, err=None, merge: bool = False) -> int:
    """Run *argv*, print its stdout compressed, return its exit code.
    *merge* sends its stderr into the compressed stream (a `2>&1` core).
    Without *merge* and without an *err* buffer, stderr is inherited, so it
    streams live; only stdout waits for the command to end."""
    import subprocess
    out = out or sys.stdout.buffer
    if not argv:
        return 2
    if merge:
        stderr = subprocess.STDOUT
    elif err is None:
        stderr = None                      # inherited: streams as the command runs
    else:
        stderr = subprocess.PIPE
    err = err or sys.stderr.buffer
    try:
        proc = subprocess.run(_resolve(argv), stdout=subprocess.PIPE, stderr=stderr)
    except OSError as e:
        err.write(("%s: %s\n" % (argv[0], e.strerror or e)).encode("utf-8", "replace"))
        err.flush()
        return 127
    raw, code = proc.stdout, proc.returncode
    text = raw
    try:
        text = _compress(raw, " ".join(argv), code)
    except Exception:       # noqa: BLE001 - raw is always the fallback
        text = raw
    out.write(text)
    out.flush()
    if proc.stderr:
        err.write(proc.stderr)
        err.flush()
    return code


def _compress(raw: bytes, command: str, code: int) -> bytes:
    from tokenme import hostcaps
    from . import compress, policy_state
    if not raw.strip() or not policy_state.offline_gate_passed():
        return raw
    res = compress(raw, command, code, host_cap_chars=hostcaps.INLINE_CAP_CHARS,
                   token_counter=policy_state.heuristic_counter)
    if not res.applied or not policy_state.kind_enabled(policy_state.base_kind(res.kind)):
        return raw
    if not policy_state.accept(res.raw_tokens, res.out_tokens, len(raw),
                               len(res.text.encode("utf-8", "surrogateescape"))):
        return raw
    _record(res, raw, command)
    return res.text.encode("utf-8", "surrogateescape")


def _record(res, raw: bytes, command: str) -> None:
    """One tracker event per wrapper rewrite (best effort)."""
    try:
        from tokenme import tracker
        tracker.record(kind="tool_call", layer=3, label="Bash", method="~est",
                       raw_tokens=res.raw_tokens, kept_tokens=res.out_tokens,
                       session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
                       metadata={"observed_by": "wrapper:PreToolUse",
                                 "compress_kind": res.kind, "lossy": res.lossy,
                                 "recall_id": res.recall_id, "exit_code": res.exit_code,
                                 "chars": len(raw), "kept_chars": len(res.text),
                                 "command": command[:200]})
    except Exception:       # noqa: BLE001
        pass
