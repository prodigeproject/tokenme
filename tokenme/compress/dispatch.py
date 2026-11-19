"""Command dispatch and host-aware exit inference for the compressor (P3-2).

Dispatch is on the parsed argv (tokenme.cmdline: a quote-aware operator
split plus shlex), never on a substring of the command. Wrappers that do not
change the output format (`env VAR=`, `sudo`, `time`, `npx`, `uv run`,
`python -m` ...) are peeled; `cd x &&` prefixes and trailing display-only
pipes (`| head`, `| tail`, `| tee`) are understood.

Exit inference: the host sends a failed Bash call on its own failure event
(hostcaps.FAILURE_EVENT), so a PostToolUse payload implies exit 0 unless the
pipeline can mask the status (`|| true`, a pipe without pipefail, `set +e`).
A masked or unknown status puts the kinds in failure mode.

Ported from TokenMe's own clean-room prototype; no third-party code.
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from tokenme import cmdline, hostcaps

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
NOISE_PROGRAMS = cmdline.NOISE_PROGRAMS
_DISPLAY_ONLY = {"head", "tail", "less", "more", "cat", "tee", "bat", "batcat", "most"}
_TEXT_FILTERS = {"grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "cut", "sort", "uniq",
                 "wc", "tr", "column", "xargs", "nl", "fold", "fmt", "rev", "paste", "join",
                 "perl", "ruby", "jless", "fx"}
_JSON_FILTERS = {"jq", "gojq", "jaq", "json_pp"}
_READ_PROGRAMS = {"cat", "head", "tail", "less", "more", "bat", "batcat", "type", "nl", "get-content",
                  "gc", "read", "view", "most", "tac", "od", "xxd", "hexdump", "strings"}
_LISTING_PROGRAMS = {"ls", "dir", "find", "fd", "tree", "du", "df", "ps", "env", "printenv", "which",
                     "where", "stat", "file", "wc", "pwd", "whoami", "date", "uname", "hostname",
                     "id", "locate", "realpath", "readlink", "basename", "dirname", "history",
                     "get-childitem", "gci"}
_TEST_RUNNERS = {"jest", "vitest", "mocha", "ava", "tap", "karma", "jasmine", "rspec", "phpunit",
                 "ctest", "behave", "ginkgo", "gotestsum", "bats", "prove", "nose2", "nosetests",
                 "trial", "pest", "kotest", "playwright", "cypress", "tox", "nox", "unittest", "ward",
                 "testthat", "busted", "minitest"}
_BUILD_PROGRAMS = {"make", "just", "task", "rake", "mix", "dotnet", "mvn", "mvnw", "gradle", "gradlew",
                   "sbt", "lein", "zig", "swift", "flutter", "dart", "bazel", "bazelisk", "buck2",
                   "meson", "ninja", "cmake", "nx", "turbo", "lerna"}
_JS_PMS = {"npm", "pnpm", "yarn", "bun", "deno"}
# Compilers and linters whose output is a list of file:line diagnostics.
_DIAG_PROGRAMS = {"tsc", "vue-tsc", "eslint", "mypy", "dmypy", "pyright", "basedpyright", "flake8",
                  "pylint", "pyflakes", "pycodestyle"}
_DIAG_SCRIPT_RE = re.compile(r"^(?:lint|eslint|typecheck|type-check|check-types|types|tsc)(?:$|[:_-])")
_HTTP_PROGRAMS = {"curl", "wget", "http", "https", "xh", "httpie", "curlie"}
_CLOUD_JSON = {"aws", "az", "gcloud", "doctl", "hcloud", "linode-cli", "scw"}
_LOG_PROGRAMS = {"journalctl", "stern", "logcli", "kail"}
_LOG_EXT_RE = re.compile(r"\.(?:log|out|err)(?:\.\d+)?$", re.I)
_JSON_EXT_RE = re.compile(r"\.(?:json|jsonl|ndjson|geojson|har)$", re.I)
_TESTISH_NAME_RE = re.compile(r"(?:^|[-_.])(?:run_?)?tests?(?:$|[-_.])|^runtests?\b")
# Never compressed: reads, listings, pipe filters, ad-hoc evals, no command.
PASSTHROUGH_KINDS = frozenset({"passthrough", "file_read", "listing", "filter", "empty"})
# Commands another product already rewrote (tokenme.coexist): left alone.
FOREIGN_PROGRAMS = ("rtk", "squeez")


@dataclass(frozen=True)
class CommandInfo:
    raw: str
    argv: Tuple[str, ...]
    program: str
    kind: str
    masked: bool
    display_pipe: Tuple[str, ...] = ()
    note: str = ""


_split_operators = cmdline.split_operators
_argv = cmdline.argv
_prog_name = cmdline.prog_name

_SUDO_ARG_FLAGS = {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "--user", "--group"}


def _peel(argv: List[str]) -> List[str]:
    """Strip env assignments and wrappers that do not change the output format."""
    i = 0
    n = len(argv)
    while i < n:
        a = argv[i]
        if _ENV_ASSIGN_RE.match(a):
            i += 1
            continue
        p = _prog_name(a)
        nxt = argv[i + 1] if i + 1 < n else ""
        if p == "env":
            i += 1
            while i < n and (argv[i].startswith("-") or _ENV_ASSIGN_RE.match(argv[i])):
                i += 2 if argv[i] in ("-u", "--unset", "-C", "--chdir", "-S") else 1
            continue
        if p in ("sudo", "doas"):
            i += 1
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in _SUDO_ARG_FLAGS else 1
            continue
        if p in ("time", "nice", "nohup", "command", "exec", "builtin", "stdbuf", "unbuffer",
                 "chronic", "ionice", "caffeinate", "dotenv", "cross-env", "winpty", "script"):
            i += 1
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in ("-n", "-c", "-o", "-e") and p in ("nice", "ionice") else 1
            if p == "dotenv" and i < n and argv[i] == "--":
                i += 1
            continue
        if p in ("timeout", "gtimeout"):
            i += 1
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in ("-s", "-k", "--signal", "--kill-after") else 1
            i += 1  # duration
            continue
        if p in ("npx", "bunx", "pnpx", "uvx"):
            i += 1
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in ("-p", "--package", "--from", "--with") else 1
            continue
        if p in ("uv", "poetry", "pipenv", "pdm", "hatch", "rye", "pixi") and nxt == "run":
            i += 2
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in ("--with", "--python", "-p", "--env", "-e", "--group",
                                      "--extra", "--package", "--directory") else 1
            continue
        if p in ("conda", "mamba", "micromamba") and nxt == "run":
            i += 2
            while i < n and argv[i].startswith("-"):
                i += 2 if argv[i] in ("-n", "--name", "-p", "--prefix") else 1
            continue
        if p in ("pnpm", "yarn", "bun", "npm") and nxt in ("exec", "dlx", "x"):
            i += 2
            if i < n and argv[i] == "--":
                i += 1
            continue
        if p == "bundle" and nxt == "exec":
            i += 2
            continue
        if p == "python":
            j = i + 1
            while j < n and argv[j].startswith("-") and argv[j] != "-m" and argv[j] != "-c":
                j += 2 if argv[j] in ("-X", "-W") else 1
            if j < n and argv[j] == "-m" and j + 1 < n:
                return [argv[j + 1]] + argv[j + 2:]
            return argv[i:]
        break
    return argv[i:]


def _first_positional(args: Sequence[str], value_flags: Sequence[str] = ()) -> Tuple[str, List[str]]:
    i = 0
    while i < len(args):
        a = args[i]
        if a in value_flags:
            i += 2
            continue
        if a.startswith("-") or a.startswith("+"):
            i += 1
            continue
        return a, list(args[i + 1:])
    return "", []


def _dispatch(argv: List[str]) -> Tuple[str, str]:
    """(kind, program) for an already-peeled argv."""
    if not argv:
        return "passthrough", ""
    prog = _prog_name(argv[0])
    args = argv[1:]
    if prog in FOREIGN_PROGRAMS:
        return "passthrough", prog
    if prog in ("pytest", "py.test"):
        return "pytest", prog
    if prog == "cargo":
        sub, _ = _first_positional(args, ("--color", "--config", "-Z", "-C", "--manifest-path"))
        if sub == "test":
            return "cargo_test", prog
        if sub == "nextest":
            return "test_generic", prog
        return "generic", prog
    if prog == "git":
        sub, rest = _first_positional(args, ("-C", "-c", "--git-dir", "--work-tree", "--namespace",
                                             "--config-env"))
        if sub == "status":
            return "git_status", prog
        if sub == "log":
            return "git_log", prog
        if sub in ("diff", "show"):
            return "git_diff", prog
        if sub == "grep":
            return "grep", prog
        if sub in ("blame", "cat-file", "ls-files", "ls-tree", "branch", "tag", "remote",
                   "rev-parse", "config", "shortlog", "reflog", "stash", "worktree", "describe"):
            return "passthrough", prog
        return "generic", prog
    if prog in ("grep", "egrep", "fgrep", "rg", "ag", "ack", "ugrep", "git-grep"):
        return "grep", prog
    if prog in ("docker", "podman", "nerdctl"):
        pos = [a for a in args if not a.startswith("-")][:3]
        if "logs" in pos:
            return "log", prog
        if pos[:1] == ["inspect"] or pos[1:2] == ["inspect"]:
            return "json", prog
        listing_sub = ("ps", "images", "ls", "stats", "top", "history", "port", "version", "info")
        if (pos[:1] and pos[0] in listing_sub) or (pos[1:2] and pos[1] in ("ls", "ps")):
            return "listing", prog
        return "generic", prog
    if prog == "docker-compose":
        sub, _ = _first_positional(args, ("-f", "--file", "-p", "--project-name"))
        return ("log" if sub == "logs" else "generic"), prog
    if prog in ("kubectl", "oc", "k"):
        sub, rest = _first_positional(args, ("-n", "--namespace", "--context", "-l", "--selector"))
        if sub == "logs":
            return "log", prog
        joined = " ".join(args)
        if sub == "get" and re.search(r"(?:^|\s)(?:-o\s*json|--output[= ]json|-ojson)(?:\s|$)", joined):
            return "json", prog
        if sub in ("get", "describe", "top", "api-resources", "api-versions", "config", "explain", "version"):
            return "listing", prog
        return "generic", prog
    if prog in _LOG_PROGRAMS or (prog == "heroku" and args[:1] == ["logs"]):
        return "log", prog
    if prog in _READ_PROGRAMS:
        files = [a for a in args if not a.startswith("-") and not re.fullmatch(r"[+-]?\d+[kKmMbB]?", a)]
        if files and all(_LOG_EXT_RE.search(f) for f in files):
            return "log", prog
        if files and all(_JSON_EXT_RE.search(f) for f in files):
            return "json", prog
        return "file_read", prog
    if prog in _HTTP_PROGRAMS or prog in _JSON_FILTERS or prog in _CLOUD_JSON:
        return "json", prog
    if prog == "gh":
        if args[:1] == ["api"] or any(a == "--json" or a.startswith("--json=") for a in args):
            return "json", prog
        return "generic", prog
    if prog in _TEST_RUNNERS:
        return "test_generic", prog
    if prog in _DIAG_PROGRAMS:
        return "diagnostics", prog
    if prog == "ruff":
        sub, _ = _first_positional(args, ("--config",))
        return ("diagnostics" if sub in ("check", "") else "generic"), prog
    if prog == "go":
        sub, _ = _first_positional(args)
        return ("test_generic" if sub == "test" else "generic"), prog
    if prog in _JS_PMS:
        sub, rest = _first_positional(args, ("--prefix", "-C", "--cwd", "--filter", "-w", "--workspace"))
        if sub in ("test", "t", "tst"):
            return "test_generic", prog
        if sub in ("run", "run-script") and rest and re.match(r"^test(?:$|[:_-])", rest[0]):
            return "test_generic", prog
        if sub in ("run", "run-script") and rest and _DIAG_SCRIPT_RE.match(rest[0]):
            return "diagnostics", prog
        if sub and _DIAG_SCRIPT_RE.match(sub) and prog in ("pnpm", "yarn", "bun"):
            return "diagnostics", prog
        if sub in ("ls", "view", "info", "outdated", "audit") and any(a == "--json" for a in args):
            return "json", prog
        return "generic", prog
    if prog in _BUILD_PROGRAMS:
        sub, _ = _first_positional(args, ("-C", "-f", "--file", "-j", "-p", "--project"))
        if sub in ("test", "tests", "check", "spec", "unittest", "test-all"):
            return "test_generic", prog
        return "generic", prog
    first = args[0] if args else ""
    if prog in ("pip", "pip3", "conda", "mamba", "brew", "gem", "apt", "dpkg", "rpm") and \
            first in ("list", "freeze", "show", "info", "search", "outdated"):
        return "listing", prog
    if prog in ("python", "node", "ruby", "perl", "deno", "bun", "php") and \
            first in ("-c", "-e", "--eval", "-p", "--print", "eval", "-r"):
        return "passthrough", prog  # ad-hoc evaluation: its output is the data the user asked for
    if prog == "python":
        script = args[0] if args else ""
        if args[1:2] == ["test"] and script.endswith("manage.py"):
            return "test_generic", prog
        if script.endswith(".py") and _TESTISH_NAME_RE.search(_prog_name(script)):
            return "test_generic", prog
        return "generic", prog
    if _TESTISH_NAME_RE.search(prog):
        return "test_generic", prog
    if prog in _LISTING_PROGRAMS:
        return "listing", prog
    if prog in NOISE_PROGRAMS:
        return "passthrough", prog
    if prog in _TEXT_FILTERS:
        return "filter", prog
    return "generic", prog


def parse_command(command: str, _depth: int = 0) -> CommandInfo:
    """Parse a shell command line into the dispatch decision."""
    command = command or ""
    if not command.strip():
        return CommandInfo(command, (), "", "passthrough", True, (), "no command")
    parts = _split_operators(command)
    # Group into segments (pipelines) separated by && || ; & newline.
    segments: List[Tuple[str, List[List[str]]]] = []
    pipefail = False
    set_plus_e = False
    for op, text in parts:
        argv = _argv(text)
        if argv[:2] == ["set", "-o"] and "pipefail" in argv:
            pipefail = True
        if argv and argv[0] == "set" and any(a.startswith("+") and "e" in a for a in argv[1:]):
            set_plus_e = True
        if op in ("|", "|&") and segments:
            segments[-1][1].append(argv)
        else:
            segments.append((op, [argv]))
    main_idx = -1
    for idx in range(len(segments) - 1, -1, -1):
        stages = segments[idx][1]
        first = _peel(stages[0]) if stages and stages[0] else []
        if first and _prog_name(first[0]) not in NOISE_PROGRAMS:
            main_idx = idx
            break
    if main_idx < 0:
        first = _peel(segments[-1][1][0]) if segments and segments[-1][1] else []
        prog = _prog_name(first[0]) if first else ""
        return CommandInfo(command, tuple(first), prog, "passthrough", True, (), "no main command")
    stages = [s for s in segments[main_idx][1] if s]
    display: List[str] = []
    while len(stages) > 1:
        last = _peel(stages[-1])
        if last and _prog_name(last[0]) in _DISPLAY_ONLY:
            display = last + (["|"] + display if display else [])
            stages.pop()
            continue
        break
    masked = set_plus_e
    if len(segments[main_idx][1]) > 1 and not pipefail:
        masked = True
    for op, _ in segments[main_idx + 1:]:
        if op in ("||", ";", "&", "\n"):
            masked = True
    # P1-1's detector also fails closed on subshells, groups, `!` and
    # compound commands this parser does not model.
    if _depth == 0 and not masked and cmdline.masked_exit(command):
        masked = True
    note = ""
    if len(stages) > 1:
        # A real filter stage decides the output format.
        last = _peel(stages[-1])
        lp = _prog_name(last[0]) if last else ""
        if lp in _JSON_FILTERS or (lp == "python" and last[1:3] == ["-m", "json.tool"]) or lp == "json.tool":
            return CommandInfo(command, tuple(last), lp, "json", masked, tuple(display), "json filter")
        return CommandInfo(command, tuple(last), lp, "filter", masked, tuple(display), "pipe filter")
    main = _peel(stages[0])
    if main and _prog_name(main[0]) in ("sh", "bash", "zsh", "dash", "ksh") and len(main) >= 3 \
            and main[1] in ("-c", "-lc", "-ic", "-ec") and _depth < 4:
        inner = parse_command(main[2], _depth + 1)
        return CommandInfo(command, inner.argv, inner.program, inner.kind, masked or inner.masked,
                           tuple(inner.display_pipe) + tuple(display), "sh -c")
    kind, prog = _dispatch(main)
    if display and kind in ("json",):
        # head/tail can cut a JSON document; validation will decide.
        note = "display pipe"
    return CommandInfo(command, tuple(main), prog, kind, masked, tuple(display), note)


def foreign_command(command: str) -> Optional[str]:
    """'command:<program>' when another product rewrote the command."""
    from tokenme import coexist
    try:
        return coexist.foreign_command(command)
    except Exception:
        return "command:unparsable"


def infer_exit(cmd: CommandInfo, exit_code: Optional[int],
               host_event: Optional[str]) -> Tuple[Optional[int], bool, str]:
    """(exit_code, failure_mode, how) after host-aware inference.

    A known code is used as given. With none, a PostToolUse payload means
    exit 0 (a failed call arrives on hostcaps.FAILURE_EVENT instead) and the
    failure event means non-zero. Failure mode is on whenever the status is
    unknown or the command can mask it, whatever the code says.
    """
    how = "given"
    if exit_code is None:
        if host_event == hostcaps.SUCCESS_EVENT and not cmd.masked:
            exit_code, how = 0, "inferred:" + host_event
        elif host_event == hostcaps.FAILURE_EVENT:
            exit_code, how = 1, "inferred:" + host_event
        else:
            how = "unknown"
    return exit_code, bool(cmd.masked or exit_code is None), how
