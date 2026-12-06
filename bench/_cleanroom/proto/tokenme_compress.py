#!/usr/bin/env python3
"""tokenme_compress - clean-room, fail-closed tool-output compressor (prototype).

Contract
--------
* Input: the saved output of ONE shell command, the original command string and
  (optionally) its exit code.  Output: either a compressed rendering or the raw
  bytes, unchanged.  Raw is the default; compression must earn its place.
* Dispatch is on the parsed argv (shlex), never on substring search of the
  command.  Wrappers (``env VAR=``, ``sudo``, ``time``, ``npx``, ``uv run``,
  ``python -m`` ...) are peeled; ``cd x &&`` prefixes and trailing display-only
  pipes (``| head``/``| tail``/``| tee``) are understood.  Each kind validates
  the format of the WHOLE input before it acts; any mismatch is a passthrough.
* Gates (all fail closed -> raw):
    1. structural/count gate: every non-marker output line is a raw line in raw
       order and the marker counts add up exactly to the lines not shown
       (grep and JSON have their own exact verifiers: per-file counts, and a
       full JSON round-trip);
    2. anchor gate: anchors of the kind's must-keep classes are re-extracted
       from raw and must all be present in the output;
    3. secret gate: lossy output needs a recall entry; raw that looks like a
       secret is never persisted, so it is emitted raw;
    4. net-win gate in real tokens (o200k via tiktoken when its BPE file is
       already cached locally, else the tokenme.estimate heuristic), counting
       every byte we add: saved >= max(24, 10% of raw).
* Elided content is recoverable byte-exactly from a content-addressed recall
  store under $TOKENME_HOME/recall (sha256 of raw; short decimal handle).
* Deterministic, idempotent (output that already carries a tokenme marker is
  passed through), stdlib only (tiktoken optional), no network.

Kinds:    pytest, cargo_test, test_generic (summary-line driven), git_status,
          git_log, git_diff (incl. git show / diff -u), grep (grep/rg/git grep),
          log, generic (unknown programs), json.  Never compressed: file reads
          (cat/head/bat of source), prose, listings (ls/find/kubectl get/docker
          ps/pip list), ad-hoc evals (python -c, node -e), pipe filters, binary.
Anchors:  test kinds: error lines, summary lines, failing test ids, file:line,
          python frames, hex ids (strict-noise lines excluded).  git log: commit/
          header/subject lines, stat summaries, hex ids, file:line.  git status:
          entry + state lines.  git diff: every header line + structural check
          that only unchanged context lines were dropped.  grep: "path (count)"
          per file + tool error lines.  log/generic: every error/warn line,
          file:line, python frames (hex ids are only guaranteed inside kept
          lines).  json: full semantic round-trip (number literals preserved).

Library:  compress(raw, command, exit_code) -> Result ; recall(id, lines=None)
CLI:      tokenme_compress.py --command "<cmd>" [--exit-code N] < raw > out
          tokenme_compress.py --recall <id> [--lines A:B]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

__version__ = "0.1.0-proto"

MIN_SAVED_TOKENS = 24
MIN_SAVED_FRACTION = 0.10
MAX_INPUT_BYTES = 16 * 1024 * 1024
DEFAULT_RECALL_ITEM_MAX = 8 * 1024 * 1024
DEFAULT_RECALL_TOTAL_MAX = 256 * 1024 * 1024
_DEFAULT_HOME = Path(__file__).resolve().parent / "home"
_DEFAULT_TOKENME_SRC = r"C:\Users\Pc\Downloads\Prodigeproject\tokenme"

# --------------------------------------------------------------------------
# Token counting (reuses tokenme.estimate; never triggers a network download)
# --------------------------------------------------------------------------

_ESTIMATE = None
_ESTIMATE_TRIED = False
_TIKTOKEN_OK: Optional[bool] = None
_O200K_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
_WORD_RE = re.compile(r"\w+|[^\w\s]")


def _estimate_module():
    """Import tokenme.estimate (installed, $TOKENME_SRC, or the default checkout)
    without writing bytecode into that checkout."""
    global _ESTIMATE, _ESTIMATE_TRIED
    if _ESTIMATE_TRIED:
        return _ESTIMATE
    _ESTIMATE_TRIED = True
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        try:
            from tokenme import estimate as est  # type: ignore
            _ESTIMATE = est
            return est
        except Exception:
            pass
        for root in (os.environ.get("TOKENME_SRC"), _DEFAULT_TOKENME_SRC):
            if not root or not os.path.isfile(os.path.join(root, "tokenme", "estimate.py")):
                continue
            sys.path.insert(0, root)
            try:
                from tokenme import estimate as est  # type: ignore
                _ESTIMATE = est
                return est
            except Exception:
                continue
            finally:
                try:
                    sys.path.remove(root)
                except ValueError:
                    pass
    finally:
        sys.dont_write_bytecode = old
    return None


def _tiktoken_cached() -> bool:
    """True only if tiktoken is importable AND the o200k BPE file is already in
    tiktoken's local cache (so loading it cannot hit the network)."""
    global _TIKTOKEN_OK
    if _TIKTOKEN_OK is not None:
        return _TIKTOKEN_OK
    ok = False
    try:
        import tiktoken  # type: ignore  # noqa: F401
        if "TIKTOKEN_CACHE_DIR" in os.environ:
            cache = os.environ["TIKTOKEN_CACHE_DIR"]
        elif "DATA_GYM_CACHE_DIR" in os.environ:
            cache = os.environ["DATA_GYM_CACHE_DIR"]
        else:
            cache = os.path.join(tempfile.gettempdir(), "data-gym-cache")
        if cache:
            key = hashlib.sha1(_O200K_URL.encode()).hexdigest()
            ok = os.path.isfile(os.path.join(cache, key))
    except Exception:
        ok = False
    _TIKTOKEN_OK = ok
    return ok


def _heuristic_tokens(text: str) -> int:
    # Same formula as tokenme.estimate.heuristic_tokens (fallback only).
    if not text:
        return 0
    pieces = _WORD_RE.findall(text)
    piece_est = sum(1 + (len(p) - 1) // 6 for p in pieces)
    return max(1, round((len(text) / 4.0 + piece_est) / 2))


def _token_safe(text: str) -> str:
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def count_tokens(text: str, force_heuristic: bool = False) -> Tuple[int, str]:
    """(tokens, method): 'tiktoken:o200k_base' or '~est'."""
    safe = _token_safe(text)
    heur = force_heuristic or not _tiktoken_cached()
    est = _estimate_module()
    if est is not None:
        return est.count_for_model(safe, model="gpt-4o", force_heuristic=heur)
    if not heur:  # tokenme not importable: same o200k counter, loaded directly
        try:
            import tiktoken  # type: ignore
            return len(tiktoken.get_encoding("o200k_base").encode(safe, disallowed_special=())), \
                "tiktoken:o200k_base"
        except Exception:
            pass
    return _heuristic_tokens(safe), "~est"


def _count_pair(a: str, b: str) -> Tuple[int, int, str]:
    na, ma = count_tokens(a)
    nb, mb = count_tokens(b)
    if ma != mb:  # never compare tokens from two different counters
        na, ma = count_tokens(a, force_heuristic=True)
        nb, mb = count_tokens(b, force_heuristic=True)
    return na, nb, ma


# --------------------------------------------------------------------------
# Shared regexes
# --------------------------------------------------------------------------

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_FILELINE_RE = re.compile(
    r"(?<![\w.\\/-])((?:[A-Za-z]:[\\/])?(?:[\w.@+~-]+[\\/])*[\w@+~-][\w.@+~-]*\.[A-Za-z][A-Za-z0-9]{0,9})"
    r":(\d+)(?::(\d+))?(?!\d)")
_PYFRAME_RE = re.compile(r'File "([^"\n]+)", line (\d+)')
_HEX_RE = re.compile(
    r"(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,64}(?![0-9A-Za-z])"
    r"|(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9A-F]*[A-F])(?=[0-9A-F]*[0-9])[0-9A-F]{7,64}(?![0-9A-Za-z])")
_FAIL_RE = re.compile(
    r"(?i)\b(?:error|errors|err|failed|failure|failures|fail|fatal|panic|panicked|exception|"
    r"traceback|abort|aborted|segmentation fault|core dumped|critical|crit|severe|emerg|alert)\b")
_EXC_RE = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception|Exit)\b|^E\s{2,}\S|\bpanicked at\b")
_WARN_RE = re.compile(r"(?i)\b(?:warn|warning|warnings|deprecated|deprecation)\b")
_SECRET_RES = (
    re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
    re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bsk-(?:ant-|proj-|live-)?[A-Za-z0-9_-]{24,}"),
    re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
)
# Marker grammar.  Every line we add starts with "[tokenme" so it can be
# recognised (idempotence, structural gate, anchor extraction).
_HAS_MARKER_RE = re.compile(r"(?m)^[ \t]*\[tokenme(?::| table )")
_MARKER_LINE_RE = re.compile(
    r"^[ \t]*\[tokenme: (?:(?P<recall>recall )|(?P<x>\u00d7)?(?P<plus>\+)?(?P<n>\d+) )[^\]]*\](?P<rest>.*)$")


def looks_secret(text: str) -> bool:
    return any(rx.search(text) for rx in _SECRET_RES)


def _norm_line(line: str) -> str:
    """Display normalisation for line kinds: drop ANSI escapes and CR overwrites."""
    if "\x1b" in line:
        line = _ANSI_RE.sub("", line)
    if "\r" in line:
        line = line.rstrip("\r")
        if "\r" in line:
            line = line.rsplit("\r", 1)[-1]
    return line


def _uniq(items) -> List[str]:
    return list(dict.fromkeys(items))


# --------------------------------------------------------------------------
# Command parsing and dispatch
# --------------------------------------------------------------------------

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_NOISE_PROGRAMS = {"cd", "pushd", "popd", "export", "set", "source", ".", "true", ":", "echo",
                   "printf", "sleep", "exit", "unset", "alias", "clear", "ulimit", "shopt",
                   "trap", "wait", "setopt", "local", "declare", "typeset", "mkdir", "rm", "touch"}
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
_HTTP_PROGRAMS = {"curl", "wget", "http", "https", "xh", "httpie", "curlie"}
_CLOUD_JSON = {"aws", "az", "gcloud", "doctl", "hcloud", "linode-cli", "scw"}
_LOG_PROGRAMS = {"journalctl", "stern", "logcli", "kail"}
_LOG_EXT_RE = re.compile(r"\.(?:log|out|err)(?:\.\d+)?$", re.I)
_JSON_EXT_RE = re.compile(r"\.(?:json|jsonl|ndjson|geojson|har)$", re.I)
_TESTISH_NAME_RE = re.compile(r"(?:^|[-_.])(?:run_?)?tests?(?:$|[-_.])|^runtests?\b")
PASSTHROUGH_KINDS = {"passthrough", "file_read", "listing", "filter", "empty"}


@dataclass(frozen=True)
class CommandInfo:
    raw: str
    argv: Tuple[str, ...]
    program: str
    kind: str
    masked: bool
    display_pipe: Tuple[str, ...] = ()
    note: str = ""


def _split_operators(cmd: str) -> List[Tuple[str, str]]:
    """Split on unquoted shell control operators -> [(op_before, text)]."""
    parts: List[Tuple[str, str]] = []
    buf: List[str] = []
    op = ""
    quote: Optional[str] = None
    depth = 0
    i, n = 0, len(cmd)

    def flush(next_op: str) -> None:
        nonlocal op, buf
        parts.append((op, "".join(buf).strip()))
        buf = []
        op = next_op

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


_REDIR_DUP_RE = re.compile(r"^(?:\d*|&)(?:>>?|<)&(?:\d+|-)$")
_REDIR_OP_RE = re.compile(r"^(?:\d*|&)(?:>>?|>\||<|<<<?)$")
_REDIR_ATTACHED_RE = re.compile(r"^(?:\d*|&)(?:>>?|>\||<)(?!&)\S+$")


_WIN_BACKSLASH_RE = re.compile(r"\\(?=[^\s\"'\\$`\n])")


def _argv(text: str) -> List[str]:
    # Windows paths (C:\x\y.exe) survive POSIX shlex: a backslash that does not
    # escape a shell-special character is kept literally.
    text = _WIN_BACKSLASH_RE.sub(r"\\\\", text)
    try:
        toks = shlex.split(text, posix=True)
    except ValueError:
        toks = text.split()
    out: List[str] = []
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


def _prog_name(tok: str) -> str:
    base = re.split(r"[\\/]", tok)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    if re.match(r"^python(?:\d+(?:\.\d+)?)?w?$", base) or base == "py":
        return "python"
    return base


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
    if prog == "go":
        sub, _ = _first_positional(args)
        return ("test_generic" if sub == "test" else "generic"), prog
    if prog in _JS_PMS:
        sub, rest = _first_positional(args, ("--prefix", "-C", "--cwd", "--filter", "-w", "--workspace"))
        if sub in ("test", "t", "tst"):
            return "test_generic", prog
        if sub in ("run", "run-script") and rest and re.match(r"^test(?:$|[:_-])", rest[0]):
            return "test_generic", prog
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
    if prog in _NOISE_PROGRAMS:
        return "passthrough", prog
    if prog in _TEXT_FILTERS:
        return "filter", prog
    return "generic", prog


def parse_command(command: str) -> CommandInfo:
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
        if first and _prog_name(first[0]) not in _NOISE_PROGRAMS:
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
            and main[1] in ("-c", "-lc", "-ic", "-ec"):
        inner = parse_command(main[2])
        return CommandInfo(command, inner.argv, inner.program, inner.kind, masked or inner.masked,
                           tuple(inner.display_pipe) + tuple(display), "sh -c")
    kind, prog = _dispatch(main)
    if display and kind in ("json",):
        # head/tail can cut a JSON document; validation will decide.
        note = "display pipe"
    return CommandInfo(command, tuple(main), prog, kind, masked, tuple(display), note)


# --------------------------------------------------------------------------
# Result / context / plan
# --------------------------------------------------------------------------


@dataclass
class Result:
    text: str
    kind: str
    applied: bool
    reason: str
    raw_tokens: int = 0
    out_tokens: int = 0
    method: str = ""
    recall_id: Optional[str] = None
    anchors_kept: int = 0
    anchors_total: int = 0
    lossy: bool = False
    elapsed_ms: float = 0.0
    missing: Tuple[str, ...] = ()

    @property
    def saved_tokens(self) -> int:
        return self.raw_tokens - self.out_tokens

    def as_dict(self) -> dict:
        return {"kind": self.kind, "applied": self.applied, "reason": self.reason,
                "raw_tokens": self.raw_tokens, "out_tokens": self.out_tokens,
                "saved_tokens": self.saved_tokens, "method": self.method,
                "recall_id": self.recall_id, "anchors_kept": self.anchors_kept,
                "anchors_total": self.anchors_total, "lossy": self.lossy,
                "elapsed_ms": round(self.elapsed_ms, 3), "missing": list(self.missing)[:10]}


@dataclass
class Ctx:
    text: str                 # decoded raw (surrogateescape)
    raw_lines: List[str]      # raw lines, '\r' kept, no '\n'
    lines: List[str]          # normalised lines (ANSI/CR stripped)
    trailing_nl: bool
    cmd: CommandInfo
    exit_code: Optional[int]
    failing: bool             # exit != 0, unknown, or masked


@dataclass
class Candidate:
    text: str
    lossy: bool
    kind: str
    check: str = "lines"       # 'lines' | 'raw_lines' | 'grep' | 'json'
    meta: dict = field(default_factory=dict)


class _Plan:
    """Per-raw-line plan: keep / elide / group.  Rendering derives every marker
    count from the plan, and accounting proves each raw line is used once."""

    def __init__(self, n: int):
        self.n = n
        self.ops: List[Tuple[int, int, str, object]] = []
        self._seq = 0

    def _add(self, pos: int, kind: str, payload: object) -> None:
        self.ops.append((pos, self._seq, kind, payload))
        self._seq += 1

    def keep(self, i: int) -> None:
        self._add(i, "keep", i)

    def elide(self, idxs: Sequence[int], label: str, indent: str = "", at_end: bool = False) -> None:
        idxs = sorted(idxs)
        if idxs:
            self._add(idxs[-1] if at_end else idxs[0], "elide", (tuple(idxs), label, indent))

    def group(self, idxs: Sequence[int], template: str) -> None:
        idxs = sorted(idxs)
        if idxs:
            self._add(idxs[0], "group", (tuple(idxs), template))

    def accounting_ok(self) -> bool:
        seen = [0] * self.n
        for _, _, kind, payload in self.ops:
            idxs = (payload,) if kind == "keep" else payload[0]  # type: ignore[index]
            for i in idxs:  # type: ignore[union-attr]
                if i < 0 or i >= self.n:
                    return False
                seen[i] += 1
        return all(s == 1 for s in seen)

    def lossy(self) -> bool:
        return any(k != "keep" for _, _, k, _ in self.ops)

    def render(self, lines: Sequence[str]) -> List[str]:
        out: List[str] = []
        for _, _, kind, payload in sorted(self.ops, key=lambda o: (o[0], o[1])):
            if kind == "keep":
                out.append(lines[payload])  # type: ignore[index]
            elif kind == "elide":
                idxs, label, indent = payload  # type: ignore[misc]
                out.append(indent + _elide_marker(idxs, label))
            else:
                idxs, template = payload  # type: ignore[misc]
                out.append("[tokenme: \u00d7%d %s] %s" % (len(idxs), _range_text(idxs)[0], template))
        return out


def _range_text(idxs: Sequence[int]) -> Tuple[str, bool]:
    a, b = idxs[0] + 1, idxs[-1] + 1
    contiguous = (b - a + 1) == len(idxs)
    return ("L%d" % a if a == b else "L%d-%d" % (a, b)), contiguous


def _elide_marker(idxs: Sequence[int], label: str) -> str:
    rng, contiguous = _range_text(idxs)
    if contiguous:
        return "[tokenme: %d %s elided %s]" % (len(idxs), label, rng)
    return "[tokenme: %d %s elided within %s]" % (len(idxs), label, rng)


def _footer(rid: str) -> str:
    return "[tokenme: recall %s; slice with --lines A:B]" % rid


def _runs(idxs: Sequence[int]) -> List[List[int]]:
    runs: List[List[int]] = []
    for i in sorted(idxs):
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


def _worth_eliding(lines: Sequence[str], idxs: Sequence[int], label: str, indent: str = "") -> bool:
    """A marker must cost clearly less than what it replaces (cheap estimate;
    the real-token net-win gate still runs on the whole output)."""
    content = "\n".join(lines[i] for i in idxs)
    marker = indent + _elide_marker(sorted(idxs), label)
    return _heuristic_tokens(content) >= 1.5 * _heuristic_tokens(marker)


def _plan_from_labels(lines: Sequence[str], labels: Sequence[Optional[str]], min_run: int = 2,
                      max_markers: int = 6) -> _Plan:
    """labels[i] is None (keep) or an elision label.  Contiguous runs of one
    label become one marker; a label with too many runs is elided with one
    non-contiguous marker; runs that are too short to pay for a marker are kept."""
    n = len(lines)
    plan = _Plan(n)
    by_label: Dict[str, List[int]] = {}
    for i, lab in enumerate(labels):
        if lab is None:
            plan.keep(i)
        else:
            by_label.setdefault(lab, []).append(i)
    for lab, idxs in by_label.items():
        runs = _runs(idxs)
        long_runs = [r for r in runs if len(r) >= min_run and _worth_eliding(lines, r, lab)]
        if len(long_runs) > max_markers and _worth_eliding(lines, idxs, lab):
            plan.elide(idxs, lab)
            continue
        for r in runs:
            if len(r) >= min_run and _worth_eliding(lines, r, lab):
                plan.elide(r, lab)
            else:
                for i in r:
                    plan.keep(i)
    return plan


def _nothing(kind: str) -> Candidate:
    """Format validated, but no line is worth dropping."""
    return Candidate("", False, kind, "nothing")


def _candidate_from_plan(ctx: Ctx, plan: _Plan, kind: str, use_raw: bool = False) -> Optional[Candidate]:
    if not plan.accounting_ok():
        raise RuntimeError("plan accounting failed")
    if not plan.lossy():
        return _nothing(kind)
    out = plan.render(ctx.raw_lines if use_raw else ctx.lines)
    return Candidate("\n".join(out), True, kind, "raw_lines" if use_raw else "lines")


# --------------------------------------------------------------------------
# Kind: pytest
# --------------------------------------------------------------------------

_PT_EQ_RE = re.compile(r"^={3,}(?: (.*?) )?={3,}$|^={6,}$")
_PT_COUNTS_RE = re.compile(
    r"^(?:\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?|rerun|selected)"
    r"(?:, | and )?)+ in \d+(?:\.\d+)?s(?: \(\d+:\d\d:\d\d(?:\.\d+)?\))?$|^no tests ran in \d+(?:\.\d+)?s$")
_PT_HEADER_RE = re.compile(
    r"^(?:platform \S+ -- Python |cachedir: |rootdir: |configfile: |inifile: |plugins: |testpaths: |"
    r"hypothesis profile |Using --randomly-seed=|benchmark: |django: |cov: |metadata: |asyncio: |"
    r"anyio |created: |timeout: |timeout method: |timeout func_only: |sensitiveurl: |"
    r"Test order randomisation|collecting \.\.\.\s*$)")
_PT_KV_RE = re.compile(r"^[a-z][\w.-]*: \S")
_PT_COLLECTED_RE = re.compile(r"^(?:collecting \.\.\. )?collected \d+ items?")
_PT_PROG_PASS_RE = re.compile(r"^(?:\S+\.\w+ )?[.sx]+\s*(?:\[\s*\d+(?:%|/\d+)\])?$")
_PT_V_RE = re.compile(r"^(\S+::\S.*?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
_PT_V_PASS_RE = re.compile(
    r"^(?:\[gw\d+\] (?:\[\s*\d+%\] )?PASSED \S+.*|\S+::\S.*? PASSED(?:\s+\[\s*\d+(?:%|/\d+)\])?\s*|PASSED \S+::\S+.*)$")
_PT_FAILED_ID_RES = (
    re.compile(r"^(?:FAILED|ERROR) (\S+)"),
    re.compile(r"^(\S+::\S+?) (?:FAILED|ERROR)\b"),
    re.compile(r"^_{2,} (\S.*?) _{2,}$"),
)


def _pytest_labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    """None if the input is not pytest output; else per-line elision labels."""
    has_counts = False
    has_start = False
    labels: List[Optional[str]] = []
    section: Optional[str] = None
    for line in lines:
        m = _PT_EQ_RE.match(line)
        if m:
            title = (m.group(1) or "").strip()
            low = title.lower()
            if _PT_COUNTS_RE.match(title):
                has_counts = True
                section = "summary"
                labels.append(None)
            elif "test session starts" in low:
                has_start = True
                section = "header"
                labels.append("header lines")
            elif low == "passes":
                section = "passes"
                labels.append("PASSES-section lines")
            else:
                section = low or section
                labels.append(None)
            continue
        if _FAIL_RE.search(line) and section in (None, "header", "progress"):
            if not (_PT_V_PASS_RE.match(line) or _PT_PROG_PASS_RE.match(line)):
                labels.append(None)
                if section == "header":
                    section = "progress"
                continue
        if section == "header":
            if _PT_COLLECTED_RE.match(line):
                section = "progress"
                labels.append(None)
                continue
            if _PT_HEADER_RE.match(line) or _PT_KV_RE.match(line):
                labels.append("header lines")
                continue
            if not line.strip():
                labels.append("header lines")
                continue
            section = "progress"
        if section in (None, "progress"):
            if _PT_COUNTS_RE.match(line):
                has_counts = True
                labels.append(None)
            elif line and _PT_PROG_PASS_RE.match(line):
                labels.append("progress lines")
            elif _PT_V_PASS_RE.match(line):
                labels.append("PASSED lines")
            else:
                labels.append(None)
            continue
        if section == "passes":
            labels.append("PASSES-section lines")
            continue
        if section == "short test summary info" and _PT_V_PASS_RE.match(line):
            labels.append("PASSED lines")
            continue
        labels.append(None)
    if not (has_counts or has_start):
        return None
    return labels


def _c_pytest(ctx: Ctx) -> Optional[Candidate]:
    labels = _pytest_labels(ctx.lines)
    if labels is None:
        return None
    plan = _plan_from_labels(ctx.lines, labels)
    return _candidate_from_plan(ctx, plan, "pytest")


# --------------------------------------------------------------------------
# Kind: cargo test
# --------------------------------------------------------------------------

_CARGO_BUILD_RE = re.compile(
    r"^\s{2,}(?:(?:Compiling|Checking|Fresh|Documenting) [\w.-]+ v\d+\.\d+\.\d+\S*(?: \(.*\))?"
    r"|Downloaded [\w.-]+ v\d+\.\d+\.\d+\S*|Downloading crates \.\.\.|Downloading [\w.-]+ v\d\S*"
    r"|(?:Updating|Locking|Adding|Blocking|Unpacking) .*)$")
_CARGO_OK_RE = re.compile(r"^test .+ \.\.\. ok$")
_CARGO_RUNNING_RE = re.compile(r"^running \d+ tests?$")
_CARGO_SUMMARY_RE = re.compile(r"^test result: ")
_CARGO_FAILED_ID_RES = (re.compile(r"^test (\S+) \.\.\. FAILED$"), re.compile(r"^---- (\S+) stdout ----$"))


def _cargo_labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    valid = any(_CARGO_RUNNING_RE.match(l) or _CARGO_SUMMARY_RE.match(l) for l in lines) or (
        any(re.match(r"^error(?:\[E\d+\])?: ", l) for l in lines)
        and any("could not compile" in l for l in lines))
    if not valid:
        return None
    labels: List[Optional[str]] = []
    for line in lines:
        if _CARGO_BUILD_RE.match(line):
            labels.append("build lines")
        elif _CARGO_OK_RE.match(line):
            labels.append("ok test lines")
        else:
            labels.append(None)
    return labels


def _c_cargo(ctx: Ctx) -> Optional[Candidate]:
    labels = _cargo_labels(ctx.lines)
    if labels is None:
        return None
    plan = _plan_from_labels(ctx.lines, labels)
    return _candidate_from_plan(ctx, plan, "cargo_test")


# --------------------------------------------------------------------------
# Kind: generic test runners (summary-line driven)
# --------------------------------------------------------------------------

_GT_PASS_RES = (
    re.compile(r"^\s*(?:PASS|PASSED|ok|OK|\u2713|\u2714|\u221a)(?::\s*|\s+)(?!\s*$)(?!\S+\s+(?:[\d.]+s|\(cached\))\s*$)\S.*$"),
    re.compile(r"^=== (?:RUN|PAUSE|CONT|NAME)\s+\S+\s*$"),
    re.compile(r"^\s*--- PASS: \S+ \([\d.]+s\)\s*$"),
    re.compile(r"^\s+[\u2713\u2714\u221a] .+$"),
    re.compile(r"^ok \d+(?: -)?(?! .*# (?:SKIP|TODO))(?: .*)?$"),
    re.compile(r"^\S+ \([\w.]+\)(?: \S.*)? \.\.\. ok$"),
    re.compile(r"^\s+Passed \S.*\[\s*[\d.]+ m?s\]$"),
    re.compile(r"^[.]{3,}\s*(?:\d+ / \d+ \(\s*\d+%\))?$"),
)
_GT_SUMMARY_RES = (
    re.compile(r"^\s*\d+ of \d+ (?:tests? )?(?:failed|passed)\b"),
    re.compile(r"^\s*Tests?:\s+.*\d+ (?:passed|failed|total)"),
    re.compile(r"^\s*Test Suites?:\s+"),
    re.compile(r"^\s*\d+ (?:passing|failing|pending)\b"),
    re.compile(r"^(?:ok|FAIL|---)\s+\S+\s+(?:[\d.]+s|\(cached\))"),
    re.compile(r"^(?:PASS|FAIL)\s*$"),
    re.compile(r"^Ran \d+ tests? in [\d.]+s$"),
    re.compile(r"^(?:OK|FAILED)(?: \(.*\))?$"),
    re.compile(r"^#\s*(?:tests|pass|fail|skip|todo)\s+\d+$"),
    re.compile(r"^\s*Tests run: \d+, Failures: \d+"),
    re.compile(r"^\s*(?:Passed|Failed)!\s+-\s+Failed:\s+\d+"),
    re.compile(r"^\d+ examples?, \d+ failures?"),
    re.compile(r"^(?:OK|FAILURES!) \(\d+ tests?"),
    re.compile(r"^\s*Tests: \d+, Assertions: \d+"),
    re.compile(r"^\s*(?:\d+ (?:tests? )?(?:passed|failed|skipped|errors?|todo)(?:,\s*|\s+|$)){2,}"),
    re.compile(r"^\s*test result: "),
)
_GT_FAILED_ID_RES = (
    re.compile(r"^\s*(?:FAIL|FAILED|ERROR|\u2717|\u2715|\u00d7)[: ]\s*(\S+)"),
    re.compile(r"^\s*--- FAIL: (\S+)"),
    re.compile(r"^not ok \d+ (?:- )?(.+?)\s*$"),
    re.compile(r"^\s*\u25cf (.+?)\s*$"),
)


def _gt_labels(lines: Sequence[str]) -> Optional[List[Optional[str]]]:
    if not any(rx.match(l) for l in lines for rx in _GT_SUMMARY_RES):
        return None
    labels: List[Optional[str]] = []
    for line in lines:
        if any(rx.match(line) for rx in _GT_SUMMARY_RES):
            labels.append(None)
        elif any(rx.match(line) for rx in _GT_PASS_RES) and not _FAIL_RE.search(line):
            labels.append("passing lines")
        else:
            labels.append(None)
    return labels


def _c_test_generic(ctx: Ctx) -> Optional[Candidate]:
    labels = _gt_labels(ctx.lines)
    if labels is None:
        return None
    plan = _plan_from_labels(ctx.lines, labels)
    return _candidate_from_plan(ctx, plan, "test_generic")


# --------------------------------------------------------------------------
# Kind: git status (long format)
# --------------------------------------------------------------------------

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


def _c_git_status(ctx: Ctx) -> Optional[Candidate]:
    lines = ctx.lines
    first = next((l for l in lines if l.strip()), "")
    if not re.match(r"^(?:On branch |HEAD detached |Not currently on any branch|interactive rebase|"
                    r"You are currently )", first):
        return None
    for l in lines:
        if not any(rx.match(l) for rx in _GS_LINE_RES):
            return None
    plan = _Plan(len(lines))
    hints = [i for i, l in enumerate(lines) if _GS_HINT_RE.match(l)]
    hint_set = set(hints)
    for i in range(len(lines)):
        if i not in hint_set:
            plan.keep(i)
    if len(hints) < 2:
        return _nothing("git_status")
    plan.elide(hints, "git hint lines", at_end=True)
    return _candidate_from_plan(ctx, plan, "git_status")


# --------------------------------------------------------------------------
# Kind: git log (default/medium/full/fuller formats)
# --------------------------------------------------------------------------

_GL_COMMIT_RE = re.compile(r"^commit ([0-9a-f]{7,64})(?: \(.*\))?$")
_GL_HEADER_RE = re.compile(r"^(?:Merge|Author|AuthorDate|Commit|CommitDate|Date|Reflog|Reflog message):\s")
_GL_GPG_RE = re.compile(r"^(?:gpg: |Primary key fingerprint: |Good \"git\" signature|"
                        r"No signature|Bad signature)")
_GL_STAT_FILE_RE = re.compile(r"^ \S.*\|\s+(?:\d+(?: [+-]+)?|Bin(?: \d+ -> \d+ bytes)?)\s*$")
_GL_STAT_SUM_RE = re.compile(r"^ \d+ files? changed(?:, \d+ insertions?\(\+\))?(?:, \d+ deletions?\(-\))?$")
_GL_NOTES_RE = re.compile(r"^Notes(?: \([^)]*\))?:$")


def _git_log_parse(lines: Sequence[str]) -> Optional[List[Tuple[int, int]]]:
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
        while i < b and (_GL_HEADER_RE.match(lines[i]) or _GL_GPG_RE.match(lines[i])):
            i += 1
        for l in lines[i:b]:
            if l == "" or l.startswith("    ") or _GL_STAT_FILE_RE.match(l) or _GL_STAT_SUM_RE.match(l) \
                    or _GL_NOTES_RE.match(l):
                continue
            return None
        commits.append((a, b))
    return commits


def _gl_anchor_bearing(line: str) -> bool:
    return bool(_HEX_RE.search(line) or _FILELINE_RE.search(line) or _PYFRAME_RE.search(line))


def _c_git_log(ctx: Ctx) -> Optional[Candidate]:
    lines = ctx.lines
    commits = _git_log_parse(lines)
    if commits is None:
        return None
    plan = _Plan(len(lines))
    for i in range(commits[0][0]):
        plan.keep(i)
    for a, b in commits:
        i = a
        plan.keep(i)
        i += 1
        while i < b and (_GL_HEADER_RE.match(lines[i]) or _GL_GPG_RE.match(lines[i])):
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
            if _GL_STAT_SUM_RE.match(l) or _gl_anchor_bearing(l) or _GL_NOTES_RE.match(l):
                plan.keep(j)
            else:
                drop.append(j)
        for r in _runs(drop):
            if len(r) >= 2 and _worth_eliding(lines, r, "lines", "    "):
                plan.elide(r, "lines", indent="    ")
            else:
                for j in r:
                    plan.keep(j)
        for j in tail_keep:
            plan.keep(j)
    return _candidate_from_plan(ctx, plan, "git_log")


# --------------------------------------------------------------------------
# Kind: git diff / git show / unified diff (never alters +/-/@@/header lines)
# --------------------------------------------------------------------------

_DF_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DF_HEADER_RES = (
    re.compile(r"^diff --git \S"), re.compile(r"^diff -\S* \S"), re.compile(r"^(?:old|new) mode \d+$"),
    re.compile(r"^(?:deleted|new) file mode \d+$"), re.compile(r"^(?:dis)?similarity index \d+%$"),
    re.compile(r"^(?:rename|copy) (?:from|to) .+$"), re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+(?: \d+)?$"),
    re.compile(r"^--- (?:\S.*)$"), re.compile(r"^\+\+\+ (?:\S.*)$"), re.compile(r"^Binary files .* differ$"),
    re.compile(r"^Only in .+: .+$"),
)
DIFF_KEEP_CONTEXT = 3
DIFF_MIN_ELIDE = 8


def _diff_parse(lines: Sequence[str]) -> Optional[Tuple[int, List[str]]]:
    """Returns (preamble_end, per-line type) or None.  Types: pre, hdr, hunk,
    add, del, ctx, meta.  Hunk line counts must match the @@ header exactly."""
    n = len(lines)
    start = next((i for i, l in enumerate(lines) if l.startswith("diff ") or
                  (l.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "))), None)
    if start is None:
        return None
    pre = list(lines[:start])
    if any(l.strip() for l in pre) and _git_log_parse(pre) is None:
        return None
    types = ["pre"] * start
    i = start
    while i < n:
        l = lines[i].rstrip("\r")
        if l.startswith("GIT binary patch") or l.startswith("diff --cc") or l.startswith("@@@"):
            return None
        m = _DF_HUNK_RE.match(l)
        if m:
            old = int(m.group(2)) if m.group(2) is not None else 1
            new = int(m.group(4)) if m.group(4) is not None else 1
            types.append("hunk")
            i += 1
            while old > 0 or new > 0:
                if i >= n:
                    return None
                h = lines[i]
                if h.startswith(" ") or h in ("", "\r"):
                    old -= 1
                    new -= 1
                    types.append("ctx")
                elif h.startswith("-"):
                    old -= 1
                    types.append("del")
                elif h.startswith("+"):
                    new -= 1
                    types.append("add")
                elif h.startswith("\\"):
                    types.append("meta")
                else:
                    return None
                if old < 0 or new < 0:
                    return None
                i += 1
            while i < n and lines[i].startswith("\\"):
                types.append("meta")
                i += 1
            continue
        if any(rx.match(l) for rx in _DF_HEADER_RES):
            types.append("hdr")
            i += 1
            continue
        return None
    return start, types


def _c_git_diff(ctx: Ctx) -> Optional[Candidate]:
    lines = ctx.raw_lines
    parsed = _diff_parse(lines)
    if parsed is None:
        return None
    _, types = parsed
    elide = set()
    i, n = 0, len(types)
    while i < n:
        if types[i] != "hunk":
            i += 1
            continue
        j = i + 1
        while j < n and types[j] in ("ctx", "add", "del", "meta"):
            j += 1
        body = list(range(i + 1, j))
        changes = [k for k in body if types[k] in ("add", "del")]
        for run in _runs([k for k in body if types[k] == "ctx"]):
            leading = not changes or run[-1] < changes[0]
            trailing = not changes or run[0] > changes[-1]
            head = 0 if leading else DIFF_KEEP_CONTEXT
            tail = 0 if trailing else DIFF_KEEP_CONTEXT
            if leading and trailing:
                head = DIFF_KEEP_CONTEXT
            mid = run[head:len(run) - tail] if tail else run[head:]
            if len(mid) >= DIFF_MIN_ELIDE:
                elide.update(mid)
        i = j
    if not elide:
        return _nothing("git_diff")
    plan = _Plan(len(lines))
    for k in range(len(lines)):
        if k not in elide:
            plan.keep(k)
    for r in _runs(sorted(elide)):
        plan.elide(r, "unchanged context lines")
    cand = _candidate_from_plan(ctx, plan, "git_diff", use_raw=True)
    if cand is not None:
        cand.meta["types"] = types
        cand.meta["elided"] = sorted(elide)
    return cand


# --------------------------------------------------------------------------
# Kind: grep / rg (group by file, per-file cap with exact counts)
# --------------------------------------------------------------------------

GREP_CAP_PER_FILE = 8
GREP_MIN_TOTAL_FOR_CAP = 30
_GREP_FLAT_RE = re.compile(r"^((?:[A-Za-z]:[\\/])?[^:\s][^:]*?):(.*)$")
_GREP_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/])?[\w.@+~,=#()\[\]{}\\/-]+(?: [\w.@+~,=#()\[\]{}\\/-]+)*$")
_GREP_CONTENT_RE = re.compile(r"^\d+:")  # match lines only; context output is rejected earlier
_GREP_MISC_RE = re.compile(r"^(?:Binary file .+ matches|(?:grep|rg|ag|ack|ugrep): .+|.+: binary file matches.*)$")
_GREP_CONTEXT_FLAGS_RE = re.compile(r"^(?:-[ABC]\d*|--(?:after|before)?-?context(?:=.*)?|-[a-zA-Z]*[ABC]\d*)$")
_GREP_LISTING_FLAGS = {"-c", "--count", "-l", "--files-with-matches", "-L", "--files-without-match",
                       "--json", "-o", "--only-matching", "--stats", "--files", "--count-matches",
                       "--vimgrep", "-Z", "--null", "--null-data"}


def _grep_groups(lines: Sequence[str], cmd: CommandInfo):
    """Parse the WHOLE input into ordered groups {path|None: [(idx, rest)]} plus
    misc line indexes (binary-match notices, tool errors).  None = not grep-shaped."""
    flags = cmd.argv[1:]
    if any(_GREP_CONTEXT_FLAGS_RE.match(a) for a in flags) or any(l == "--" for l in lines):
        return None
    if any(a in _GREP_LISTING_FLAGS for a in flags):
        return None
    nonblank = [i for i, l in enumerate(lines) if l.strip()]
    if not nonblank:
        return None
    groups: Dict[Optional[str], List[Tuple[int, str]]] = {}
    misc: List[int] = []
    first = lines[nonblank[0]]
    heading = ("--heading" in flags) or (
        len(nonblank) > 1 and not _GREP_CONTENT_RE.match(first) and not _GREP_FLAT_RE.match(first)
        and _GREP_CONTENT_RE.match(lines[nonblank[1]]) is not None)
    if heading:
        cur: Optional[str] = None
        prev_blank = True
        for i, l in enumerate(lines):
            if not l.strip():
                prev_blank = True
                continue
            if _GREP_CONTENT_RE.match(l) and cur is not None:
                groups[cur].append((i, l))
            elif prev_blank and not _GREP_CONTENT_RE.match(l) and _GREP_PATH_RE.match(l):
                cur = l
                if cur in groups:
                    return None
                groups[cur] = []
            else:
                return None
            prev_blank = False
        if any(not v for v in groups.values()):
            return None
        return groups, misc
    single = all(_GREP_CONTENT_RE.match(lines[i]) or _GREP_MISC_RE.match(lines[i]) for i in nonblank)
    for i in nonblank:
        l = lines[i]
        if _GREP_MISC_RE.match(l):
            misc.append(i)
            continue
        if single:
            groups.setdefault(None, []).append((i, l))
            continue
        m = _GREP_FLAT_RE.match(l)
        if not m or not _GREP_PATH_RE.match(m.group(1)):
            return None
        groups.setdefault(m.group(1), []).append((i, m.group(2)))
    if any(not lines[i].strip() for i in range(nonblank[0], nonblank[-1])):
        return None  # blank lines inside flat output: not grep-shaped
    paths = [p for p in groups if p is not None]
    if paths and sum(1 for p in paths if re.search(r"[\\/.]", p)) * 2 < len(paths):
        return None
    if len(misc) * 20 > len(nonblank):
        return None
    return groups, misc


def _grep_header(path: Optional[str], n: int) -> str:
    return ("%s (%d)" % (path, n)) if path is not None else ("(%d matches)" % n)


def _c_grep(ctx: Ctx) -> Optional[Candidate]:
    lines = ctx.lines
    parsed = _grep_groups(lines, ctx.cmd)
    if parsed is None:
        return None
    groups, misc = parsed
    for items in groups.values():
        for _, rest in items:
            if _MARKER_LINE_RE.match(rest) or _HAS_MARKER_RE.search(rest):
                return None
    total = sum(len(v) for v in groups.values())
    cap = GREP_CAP_PER_FILE if total >= GREP_MIN_TOTAL_FOR_CAP else 10 ** 9
    out: List[str] = []
    lossy = False
    for path, items in groups.items():
        out.append(_grep_header(path, len(items)))
        shown = items if len(items) <= cap + 2 else items[:cap]
        out.extend(rest for _, rest in shown)
        hidden = items[len(shown):]
        if hidden:
            lossy = True
            rng, contig = _range_text([i for i, _ in hidden])
            out.append("[tokenme: +%d more %s%s]" % (len(hidden), "" if contig else "within ", rng))
    out.extend(lines[i] for i in misc)
    return Candidate("\n".join(out), lossy, "grep", "grep")


def _verify_grep(ctx: Ctx, out_text: str) -> Optional[str]:
    """Re-derive groups from raw and walk the output: exact header counts,
    verbatim shown lines (a prefix of the file's matches), exact '+N more'."""
    parsed = _grep_groups(ctx.lines, ctx.cmd)
    if parsed is None:
        return "grep reparse failed"
    groups, misc = parsed
    out = out_text.split("\n")
    pos = 0
    for path, items in groups.items():
        rests = [r for _, r in items]
        if pos >= len(out) or out[pos] != _grep_header(path, len(rests)):
            return "missing/incorrect header for %s" % path
        pos += 1
        shown = 0
        while shown < len(rests) and pos < len(out) and not _MARKER_LINE_RE.match(out[pos]):
            if out[pos] != rests[shown]:
                return "content mismatch for %s" % path
            shown += 1
            pos += 1
        if shown < len(rests):
            mk = _MARKER_LINE_RE.match(out[pos]) if pos < len(out) else None
            if not mk or not mk.group("plus") or int(mk.group("n")) != len(rests) - shown:
                return "hidden count mismatch for %s" % path
            pos += 1
    for i in misc:
        if pos >= len(out) or out[pos] != ctx.lines[i]:
            return "misc line missing"
        pos += 1
    if pos != len(out):
        return "trailing output"
    return None


# --------------------------------------------------------------------------
# Kinds: log + generic (templates with exact counts; errors verbatim)
# --------------------------------------------------------------------------

_LOG_START_RE = re.compile(
    r"^(?:\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?"
    r"|\[?\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}"
    r"|[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}"
    r"|\[?\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\]?\s"
    r"|\d{10}(?:\.\d+)?\s"
    r"|[IWEFD]\d{4} \d{2}:\d{2}:\d{2}"
    r"|\[?(?:TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|FATAL|CRITICAL|SEVERE)\]?[\s:]"
    r"|\{\"(?:time|ts|timestamp|level|@timestamp|msg|message|severity)\""
    r"|[\w.-]+\s+\|\s)")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HEXRUN_RE = re.compile(r"(?:(?<=0x)|(?<![0-9A-Za-z]))(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{6,}(?![0-9A-Za-z])")
_DIGITS_RE = re.compile(r"\d+")
_TB_START_RE = re.compile(r"^\s*Traceback \(most recent call last\):\s*$")
_TB_CHAIN_RE = re.compile(r"^(?:During handling of the above exception|The above exception was the direct cause)")
_STACK_FRAME_RE = re.compile(r"^\s+at \S|^\s*\.\.\. \d+ more\s*$|^Caused by: |^\s+\.\.\. \d+ (?:more|common frames)")
LOG_HEAD = 5
LOG_TAIL = 10
LOG_TAIL_FAILING = 20
LOG_MIN_GROUP = 3
GENERIC_MIN_RUN = 6
GENERIC_TAIL = 8
GENERIC_TAIL_FAILING = 12
GENERIC_MIN_IDENTICAL = 3


def _is_error_line(line: str) -> bool:
    return bool(_FAIL_RE.search(line) or _EXC_RE.search(line))


def _is_warn_line(line: str) -> bool:
    return bool(_WARN_RE.search(line))


def _atomic_blocks(lines: Sequence[str]) -> List[Tuple[int, int]]:
    """Inclusive (start, end) spans of tracebacks / stack traces / panics."""
    blocks: List[Tuple[int, int]] = []
    n = len(lines)
    i = 0
    while i < n:
        l = lines[i]
        if _TB_START_RE.match(l):
            j = i + 1
            while j < n:
                cur = lines[j]
                if cur[:1].isspace() and cur.strip():
                    j += 1
                    continue
                if _TB_START_RE.match(cur) or _TB_CHAIN_RE.match(cur):
                    j += 1
                    continue
                if not cur.strip():
                    nxt = lines[j + 1] if j + 1 < n else ""
                    if _TB_CHAIN_RE.match(nxt) or _TB_START_RE.match(nxt):
                        j += 1
                        continue
                    break
                # exception line ends the block, unless a chained traceback follows
                end = j
                k = j + 1
                if k + 1 < n and not lines[k].strip() and _TB_CHAIN_RE.match(lines[k + 1]):
                    j = k
                    continue
                j = end + 1
                break
            blocks.append((i, min(j, n) - 1))
            i = j
            continue
        if re.search(r"\bpanicked at\b|^panic: |^goroutine \d+ \[", l):
            j = i + 1
            while j < n and lines[j].strip():
                j += 1
            blocks.append((i, j - 1))
            i = j
            continue
        if i + 1 < n and _STACK_FRAME_RE.match(lines[i + 1]) and (_EXC_RE.search(l) or _FAIL_RE.search(l)):
            j = i + 1
            while j < n and (_STACK_FRAME_RE.match(lines[j])):
                j += 1
            blocks.append((i, j - 1))
            i = j
            continue
        i += 1
    return blocks


def _mask_token(tok: str) -> str:
    if _FILELINE_RE.search(tok):
        return tok
    t = _UUID_RE.sub("*", tok)
    t = _HEXRUN_RE.sub("*", t)
    return _DIGITS_RE.sub("*", t)


def _template_key(line: str) -> Tuple[str, ...]:
    return tuple(_mask_token(t) for t in line.split())


def _render_template(members: Sequence[str]) -> str:
    rows = [m.split() for m in members]
    out: List[str] = []
    for p in range(len(rows[0])):
        vals = [r[p] for r in rows]
        first = vals[0]
        distinct = _uniq(vals)
        if len(distinct) == 1:
            out.append(first)
            continue
        if len(distinct) <= 3:
            pre = os.path.commonprefix(distinct)
            suf = os.path.commonprefix([d[len(pre):][::-1] for d in distinct])[::-1]
            mids = [d[len(pre):len(d) - len(suf)] for d in distinct]
            out.append("%s{%s}%s" % (pre, "|".join(mids), suf))
            continue
        masked = _mask_token(first)
        if masked.count("*") == 1:
            pre, post = masked.split("*")
            cores = []
            for v in vals:
                core = v[len(pre):len(v) - len(post)] if post else v[len(pre):]
                if not core.isdigit() or not v.startswith(pre) or not v.endswith(post):
                    cores = []
                    break
                cores.append(core)
            if cores:
                lo = min(cores, key=lambda c: (int(c), c))
                hi = max(cores, key=lambda c: (int(c), c))
                out.append("%s%s..%s%s" % (pre, lo, hi, post))
                continue
        out.append(masked)
    return " ".join(out)


def _log_shaped(lines: Sequence[str]) -> bool:
    nonblank = [l for l in lines if l.strip()]
    if len(nonblank) < 8:
        return False
    starts = sum(1 for l in nonblank if _LOG_START_RE.match(l))
    return starts * 10 >= len(nonblank) * 6


def _protected(lines: Sequence[str], head: int, tail: int) -> List[bool]:
    n = len(lines)
    keep = [False] * n
    for a, b in _atomic_blocks(lines):
        for k in range(a, b + 1):
            keep[k] = True
    for k in range(min(head, n)):
        keep[k] = True
    for k in range(max(0, n - tail), n):
        keep[k] = True
    for k, l in enumerate(lines):
        if _is_error_line(l) or _PYFRAME_RE.search(l):
            keep[k] = True
    return keep


def _rle_identical_warn(lines: Sequence[str], limit: int, atomic: set, plan: _Plan,
                        used: List[bool]) -> None:
    """Byte-identical consecutive warn-only lines before `limit`: keep the first,
    elide the exact repeats with an exact count.  Error lines are never RLE'd."""
    i = 0
    while i < limit:
        l = lines[i]
        if used[i] or i in atomic or not l.strip() or not _is_warn_line(l) or _is_error_line(l):
            i += 1
            continue
        j = i + 1
        while j < limit and lines[j] == l and not used[j] and j not in atomic:
            j += 1
        if j - i >= GENERIC_MIN_IDENTICAL and _worth_eliding(lines, list(range(i + 1, j)), "identical lines"):
            plan.keep(i)
            plan.elide(list(range(i + 1, j)), "identical lines")
            for k in range(i, j):
                used[k] = True
        i = j


def _c_generic(ctx: Ctx) -> Optional[Candidate]:
    lines = ctx.lines
    if _log_shaped(lines):
        return _log_compress(ctx, "log")
    n = len(lines)
    tail = GENERIC_TAIL_FAILING if ctx.failing else GENERIC_TAIL
    keep = _protected(lines, 0, tail)
    atomic = {k for a, b in _atomic_blocks(lines) for k in range(a, b + 1)}
    for k, l in enumerate(lines):
        if _is_warn_line(l):
            keep[k] = True
    plan = _Plan(n)
    used = [False] * n
    tail_start = max(0, n - tail)
    _rle_identical_warn(lines, tail_start, atomic, plan, used)
    i = 0
    while i < n:
        if used[i]:
            i += 1
            continue
        if keep[i]:
            plan.keep(i)
            used[i] = True
            i += 1
            continue
        key = _template_key(lines[i])
        j = i + 1
        while j < n and not keep[j] and not used[j] and _template_key(lines[j]) == key:
            j += 1
        if j - i >= GENERIC_MIN_RUN and any(re.search(r"[A-Za-z]{2}", t) for t in key):
            plan.keep(i)
            plan.elide(list(range(i + 1, j - 1)), "similar lines")
            plan.keep(j - 1)
        else:
            for k in range(i, j):
                plan.keep(k)
        for k in range(i, j):
            used[k] = True
        i = j
    return _candidate_from_plan(ctx, plan, "generic")


def _log_compress(ctx: Ctx, kind: str) -> Optional[Candidate]:
    lines = ctx.lines
    n = len(lines)
    # records: a LOG_START line plus following continuation lines
    rec_of = [0] * n
    rid = -1
    for k, l in enumerate(lines):
        if _LOG_START_RE.match(l) or rid < 0:
            rid += 1
        rec_of[k] = rid
    records: Dict[int, List[int]] = {}
    for k in range(n):
        records.setdefault(rec_of[k], []).append(k)
    keep = _protected(lines, LOG_HEAD, LOG_TAIL_FAILING if ctx.failing else LOG_TAIL)
    boundary = [False] * n
    for idxs in records.values():
        err = any(_is_error_line(lines[k]) for k in idxs)
        warn = any(_is_warn_line(lines[k]) for k in idxs)
        if err or warn or len(idxs) > 1 or any(keep[k] for k in idxs):
            for k in idxs:
                keep[k] = True
            if err or warn:
                for k in idxs:
                    boundary[k] = True
    plan = _Plan(n)
    seg: List[int] = []

    def flush_segment() -> None:
        groups: Dict[Tuple[str, ...], List[int]] = {}
        for k in seg:
            groups.setdefault(_template_key(lines[k]), []).append(k)
        for key, idxs in groups.items():
            if len(idxs) >= LOG_MIN_GROUP and key:
                plan.group(idxs, _render_template([lines[k] for k in idxs]))
            else:
                for k in idxs:
                    plan.keep(k)
        seg.clear()

    for k in range(n):
        if keep[k]:
            if boundary[k]:
                flush_segment()
            plan.keep(k)
        else:
            seg.append(k)
    flush_segment()
    return _candidate_from_plan(ctx, plan, kind)


def _c_log(ctx: Ctx) -> Optional[Candidate]:
    if _log_shaped(ctx.lines):
        return _log_compress(ctx, "log")
    return _c_generic(ctx)


# --------------------------------------------------------------------------
# Kind: JSON (lossless minify, or a round-trippable table for uniform arrays)
# --------------------------------------------------------------------------

JSON_TABLE_MIN_ROWS = 4
_JSON_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[^"\s]+|\s+', re.S)
_TABLE_MARK_RE = re.compile(r"^\[tokenme table @t(\d+) rows=(\d+)\]$")
_PLACEHOLDER_RE = re.compile(r"^@t\d+$")


def _canon_decoder():
    return json.JSONDecoder(object_pairs_hook=lambda p: ("o", tuple(p)),
                            parse_float=lambda x: ("f", x), parse_int=lambda x: ("i", x),
                            parse_constant=lambda x: ("c", x))


def _json_stream(text: str) -> Optional[List[Tuple[object, int, int]]]:
    """Parse one or more concatenated JSON values -> [(canon, start, end)]."""
    dec = _canon_decoder()
    out = []
    i, n = 0, len(text)
    ws = re.compile(r"[ \t\r\n]*")
    i = ws.match(text, i).end()
    while i < n:
        try:
            val, end = dec.raw_decode(text, i)
        except ValueError:
            return None
        out.append((val, i, end))
        i = ws.match(text, end).end()
    return out or None


def _json_minify(s: str) -> str:
    return "".join(t for t in _JSON_TOKEN_RE.findall(s) if not t[0].isspace())


def _ser(v) -> str:
    if isinstance(v, tuple):
        if v[0] == "o":
            return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _ser(x) for k, x in v[1]) + "}"
        return v[1]
    if isinstance(v, list):
        return "[" + ",".join(_ser(x) for x in v) + "]"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if v is True:
        return "true"
    if v is False:
        return "false"
    return "null"


def _is_scalar(v) -> bool:
    return not isinstance(v, list) and not (isinstance(v, tuple) and v[0] == "o")


def _all_strings(v, acc: List[str]) -> None:
    if isinstance(v, str):
        acc.append(v)
    elif isinstance(v, list):
        for x in v:
            _all_strings(x, acc)
    elif isinstance(v, tuple) and v[0] == "o":
        for k, x in v[1]:
            acc.append(k)
            _all_strings(x, acc)


def _tabulate(v, tables: List[Tuple[Tuple[str, ...], list]]):
    if isinstance(v, list):
        if (len(v) >= JSON_TABLE_MIN_ROWS and all(isinstance(x, tuple) and x[0] == "o" for x in v)):
            keys = tuple(k for k, _ in v[0][1])
            if len(keys) >= 2 and len(set(keys)) == len(keys) and all(
                    tuple(k for k, _ in x[1]) == keys and all(_is_scalar(y) for _, y in x[1]) for x in v):
                tables.append((keys, v))
                return "@t%d" % len(tables)
        return [_tabulate(x, tables) for x in v]
    if isinstance(v, tuple) and v[0] == "o":
        return ("o", tuple((k, _tabulate(x, tables)) for k, x in v[1]))
    return v


def decode_json_output(text: str):
    """Inverse of the JSON encodings (used by the gate and tests)."""
    body = text[:-1] if text.endswith("\n") else text
    lines = body.split("\n")
    if len(lines) > 1 and _TABLE_MARK_RE.match(lines[1]):
        dec = _canon_decoder()
        skeleton = dec.decode(lines[0])
        tables = {}
        i = 1
        while i < len(lines):
            m = _TABLE_MARK_RE.match(lines[i])
            if not m:
                raise ValueError("bad table marker")
            name, rows = "@t" + m.group(1), int(m.group(2))
            keys = json.loads(lines[i + 1])
            vals = []
            for rl in lines[i + 2:i + 2 + rows]:
                row = dec.decode("[" + rl + "]")
                if len(row) != len(keys):
                    raise ValueError("bad row width")
                vals.append(("o", tuple(zip(keys, row))))
            if len(vals) != rows:
                raise ValueError("bad row count")
            tables[name] = vals
            i += 2 + rows

        def sub(v):
            if isinstance(v, str) and v in tables:
                return tables[v]
            if isinstance(v, list):
                return [sub(x) for x in v]
            if isinstance(v, tuple) and v[0] == "o":
                return ("o", tuple((k, sub(x)) for k, x in v[1]))
            return v
        return [sub(skeleton)]
    stream = _json_stream(body)
    if stream is None:
        raise ValueError("not json")
    return [v for v, _, _ in stream]


def _c_json(ctx: Ctx) -> Optional[Candidate]:
    text = ctx.text[1:] if ctx.text.startswith("\ufeff") else ctx.text
    stream = _json_stream(text)
    if stream is None:
        return None
    canon = [v for v, _, _ in stream]
    minified = "\n".join(_json_minify(text[a:b]) for _, a, b in stream)
    best = minified
    if len(stream) == 1:
        strings: List[str] = []
        _all_strings(canon[0], strings)
        if not any(_PLACEHOLDER_RE.match(s) for s in strings):
            tables: List[Tuple[Tuple[str, ...], list]] = []
            skeleton = _tabulate(canon[0], tables)
            if tables:
                parts = [_ser(skeleton)]
                for t, (keys, rows) in enumerate(tables, 1):
                    parts.append("[tokenme table @t%d rows=%d]" % (t, len(rows)))
                    parts.append(json.dumps(list(keys), ensure_ascii=False, separators=(",", ":")))
                    for r in rows:
                        parts.append(",".join(_ser(y) for _, y in r[1]))
                table_text = "\n".join(parts)
                try:
                    table_text.encode("utf-8")
                    if decode_json_output(table_text) == canon and \
                            count_tokens(table_text)[0] < count_tokens(minified)[0]:
                        best = table_text
                except Exception:
                    pass
    try:
        if decode_json_output(best) != canon:
            return None
    except Exception:
        return None
    return Candidate(best, False, "json", "json", {"canon": canon})


# --------------------------------------------------------------------------
# Anchor gate
# --------------------------------------------------------------------------

_FAMILY = {"pytest": "test", "cargo_test": "test", "test_generic": "test", "git_status": "status",
           "git_log": "gitlog", "git_diff": "diff", "grep": "grep", "log": "lines",
           "generic": "lines", "json": "json"}


def _strip_marker_prefix(line: str) -> Optional[str]:
    """None for pure marker lines; template text for group lines; line otherwise."""
    m = _MARKER_LINE_RE.match(line)
    if not m:
        return line
    rest = m.group("rest").strip()
    return rest if rest else None


def _noise_mask(kind: str, lines: Sequence[str]) -> List[bool]:
    if kind == "pytest":
        labels = _pytest_labels(lines) or [None] * len(lines)
    elif kind == "cargo_test":
        labels = _cargo_labels(lines) or [None] * len(lines)
    elif kind == "test_generic":
        labels = _gt_labels(lines) or [None] * len(lines)
    else:
        return [False] * len(lines)
    return [lab is not None for lab in labels]


def _token_anchors(line: str, classes: Sequence[str], acc: Dict[str, List[str]]) -> None:
    if "fileline" in classes:
        for m in _FILELINE_RE.finditer(line):
            acc.setdefault("fileline", []).append(m.group(0))
    if "pyframe" in classes:
        for m in _PYFRAME_RE.finditer(line):
            acc.setdefault("pyframe", []).append("%s:%s" % (m.group(1), m.group(2)))
    if "hexid" in classes:
        for m in _HEX_RE.finditer(line):
            acc.setdefault("hexid", []).append(m.group(0))


def extract_anchors(kind: str, lines: Sequence[str], cmd: Optional[CommandInfo] = None) -> Dict[str, List[str]]:
    """Must-keep anchors per class, computed from raw lines only."""
    fam = _FAMILY.get(kind, "lines")
    acc: Dict[str, List[str]] = {}
    if fam == "grep":
        parsed = _grep_groups(lines, cmd or parse_command("grep"))
        if parsed is not None:
            groups, misc = parsed
            for path, items in groups.items():
                acc.setdefault("grep_file_count", []).append(_grep_header(path, len(items)))
            for i in misc:
                acc.setdefault("error_line", []).append(lines[i])
    if fam == "test":
        noise = _noise_mask(kind, lines)
        fail_res = {"pytest": _PT_FAILED_ID_RES, "cargo_test": _CARGO_FAILED_ID_RES}.get(kind, _GT_FAILED_ID_RES)
        summ = {"pytest": (_PT_COUNTS_RE,), "cargo_test": (_CARGO_SUMMARY_RE,)}.get(kind, _GT_SUMMARY_RES)
        for k, l in enumerate(lines):
            if noise[k]:
                continue
            if _is_error_line(l):
                acc.setdefault("error_line", []).append(l)
            if any(rx.match(l) for rx in summ) or (kind == "pytest" and _PT_EQ_RE.match(l) and
                                                   _PT_COUNTS_RE.match((_PT_EQ_RE.match(l).group(1) or ""))):
                acc.setdefault("summary_line", []).append(l)
            for rx in fail_res:
                m = rx.match(l)
                if m:
                    acc.setdefault("failing_test", []).append(m.group(1))
            _token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    elif fam == "gitlog":
        commits = _git_log_parse(lines) or []
        for a, b in commits:
            j = a
            while j < b and (j == a or _GL_HEADER_RE.match(lines[j])):
                acc.setdefault("header_line", []).append(lines[j])
                j += 1
            subj = next((lines[k] for k in range(j, b) if lines[k].strip()), None)
            if subj is not None and subj.startswith("    "):
                acc.setdefault("subject_line", []).append(subj)
        for l in lines:
            if _GL_STAT_SUM_RE.match(l):
                acc.setdefault("summary_line", []).append(l)
            _token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    elif fam == "status":
        for l in lines:
            m = _GS_ENTRY_RE.match(l)
            if m:
                acc.setdefault("changed_path", []).append(l)
            elif l.strip() and not _GS_HINT_RE.match(l):
                acc.setdefault("status_line", []).append(l)
    elif fam == "diff":
        for l in lines:
            if l.startswith("diff ") or l.startswith("+++ ") or l.startswith("--- "):
                acc.setdefault("changed_path", []).append(l)
    elif fam == "lines":
        for l in lines:
            if _is_error_line(l) or _is_warn_line(l):
                acc.setdefault("error_line", []).append(l)
            _token_anchors(l, ("fileline", "pyframe"), acc)
    return {k: _uniq(v) for k, v in acc.items()}


_LINE_CLASSES = {"error_line", "summary_line", "header_line", "subject_line", "changed_path",
                 "status_line", "grep_file_count"}


def _anchor_gate(kind: str, ref_lines: Sequence[str], out_text: str,
                 cmd: Optional[CommandInfo] = None) -> Tuple[int, int, List[str]]:
    want = extract_anchors(kind, ref_lines, cmd)
    out_lines = out_text.split("\n")
    line_set = set(l for l in out_lines if not _MARKER_LINE_RE.match(l))
    token_text = [t for t in (_strip_marker_prefix(l) for l in out_lines) if t is not None]
    have: Dict[str, set] = {}
    acc: Dict[str, List[str]] = {}
    for l in token_text:
        _token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    for k, v in acc.items():
        have[k] = set(v)
    blob = "\n".join(token_text)
    total = kept = 0
    missing: List[str] = []
    for cls, vals in want.items():
        for v in vals:
            total += 1
            if cls in _LINE_CLASSES:
                ok = v in line_set
            elif cls in ("fileline", "pyframe", "hexid"):
                ok = v in have.get(cls, set())
            else:  # identifiers (failing test ids): bounded occurrence in output
                ok = re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w])", blob) is not None
            if ok:
                kept += 1
            else:
                missing.append("%s:%s" % (cls, v[:80]))
    return kept, total, missing


def _structure_gate(ref_lines: Sequence[str], out_text: str) -> Optional[str]:
    """Every non-marker output line is a ref line, in order; marker counts add up."""
    j = 0
    claimed = 0
    verbatim = 0
    nref = len(ref_lines)
    for ol in out_text.split("\n"):
        m = _MARKER_LINE_RE.match(ol)
        if m:
            if m.group("recall"):
                continue
            if m.group("plus"):
                return "unexpected +N marker"
            claimed += int(m.group("n"))
            continue
        while j < nref and ref_lines[j] != ol:
            j += 1
        if j >= nref:
            return "output line not found in raw order: %r" % ol[:60]
        j += 1
        verbatim += 1
    if verbatim + claimed != nref:
        return "count mismatch: %d shown + %d claimed != %d raw" % (verbatim, claimed, nref)
    return None


def _diff_gate(ctx: Ctx, cand: Candidate) -> Optional[str]:
    parsed = _diff_parse(ctx.raw_lines)
    if parsed is None:
        return "diff reparse failed"
    _, types = parsed
    for k in cand.meta.get("elided", []):
        if types[k] != "ctx":
            return "elided a non-context diff line"
    return _structure_gate(ctx.raw_lines, cand.text)


# --------------------------------------------------------------------------
# Recall store
# --------------------------------------------------------------------------


def home_dir(home: Optional[str] = None) -> Path:
    return Path(home or os.environ.get("TOKENME_HOME") or _DEFAULT_HOME)


def _recall_dir(home: Optional[str]) -> Path:
    return home_dir(home) / "recall"


def recall_id_for(raw_bytes: bytes) -> Tuple[str, str]:
    sha = hashlib.sha256(raw_bytes).hexdigest()
    return "%012d" % (int(sha[:16], 16) % 10 ** 12), sha


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def store_raw(raw_bytes: bytes, home: Optional[str] = None) -> Tuple[Optional[str], str]:
    """Persist raw bytes; returns (recall_id, reason).  Fails closed."""
    rid, sha = recall_id_for(raw_bytes)
    if looks_secret(raw_bytes.decode("utf-8", "replace")):
        return None, "secret"
    item_max = _env_int("TOKENME_RECALL_ITEM_MAX", DEFAULT_RECALL_ITEM_MAX)
    total_max = _env_int("TOKENME_RECALL_MAX_BYTES", DEFAULT_RECALL_TOTAL_MAX)
    if len(raw_bytes) > item_max:
        return None, "recall_item_cap"
    d = _recall_dir(home)
    try:
        d.mkdir(parents=True, exist_ok=True)
        target = d / ("%s-%s.bin" % (rid, sha))
        others = [p for p in d.glob("%s-*.bin" % rid) if p.name != target.name]
        if others:
            return None, "recall_id_collision"
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() == sha:
                return rid, "ok"
            return None, "recall_corrupt"
        used = sum(p.stat().st_size for p in d.glob("*.bin"))
        if used + len(raw_bytes) > total_max:
            return None, "recall_total_cap"
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(d))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bytes)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, str(target))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        if hashlib.sha256(target.read_bytes()).hexdigest() != sha:
            return None, "recall_verify_failed"
        return rid, "ok"
    except OSError as exc:
        return None, "recall_io:%s" % exc.__class__.__name__


def recall(rid: str, lines: Optional[str] = None, home: Optional[str] = None) -> bytes:
    """Byte-exact retrieval; lines is 'A:B' (1-based, inclusive; either side optional)."""
    d = _recall_dir(home)
    rid = rid.strip()
    if re.fullmatch(r"[0-9a-f]{64}", rid):
        cands = list(d.glob("*-%s.bin" % rid))
    elif re.fullmatch(r"\d{12}", rid):
        cands = list(d.glob("%s-*.bin" % rid))
    else:
        raise KeyError("bad recall id")
    if len(cands) != 1:
        raise KeyError("recall id not found" if not cands else "ambiguous recall id")
    data = cands[0].read_bytes()
    sha = cands[0].name.split("-", 1)[1][:-4]
    if hashlib.sha256(data).hexdigest() != sha:
        raise KeyError("recall entry corrupt")
    if not lines:
        return data
    m = re.fullmatch(r"(\d*):(\d*)", lines.strip())
    if not m:
        raise ValueError("--lines must be A:B")
    chunks = data.split(b"\n")
    pieces = [c + b"\n" for c in chunks[:-1]] + ([chunks[-1]] if chunks[-1] else [])
    a = int(m.group(1)) if m.group(1) else 1
    b = int(m.group(2)) if m.group(2) else len(pieces)
    if a < 1 or b < a:
        raise ValueError("bad line range")
    return b"".join(pieces[a - 1:b])


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------

_KINDS: Dict[str, Callable[[Ctx], Optional[Candidate]]] = {
    "pytest": _c_pytest, "cargo_test": _c_cargo, "test_generic": _c_test_generic,
    "git_status": _c_git_status, "git_log": _c_git_log, "git_diff": _c_git_diff, "grep": _c_grep,
    "log": _c_log, "generic": _c_generic, "json": _c_json,
}


def _decode(raw) -> Tuple[bytes, str]:
    if isinstance(raw, bytes):
        return raw, raw.decode("utf-8", "surrogateescape")
    return raw.encode("utf-8", "surrogateescape"), raw


def compress(raw, command: str = "", exit_code: Optional[int] = None, *, home: Optional[str] = None,
             kind: Optional[str] = None, persist: bool = True) -> Result:
    """Compress one command output.  Never raises; on any doubt returns raw."""
    t0 = time.perf_counter()
    raw_bytes, text = _decode(raw)

    def passthrough(reason: str, k: str = "", missing: Sequence[str] = (), kept: int = 0,
                    total: int = 0) -> Result:
        return Result(text, k or "passthrough", False, reason, anchors_kept=kept, anchors_total=total,
                      elapsed_ms=(time.perf_counter() - t0) * 1000, missing=tuple(missing))

    try:
        if not text.strip():
            return passthrough("empty")
        if len(raw_bytes) > MAX_INPUT_BYTES:
            return passthrough("too_large")
        if _HAS_MARKER_RE.search(text):
            return passthrough("already_compressed")
        if "\x00" in text:
            return passthrough("binary")
        cmd = parse_command(command)
        k = kind or cmd.kind
        if k in PASSTHROUGH_KINDS or k not in _KINDS:
            return passthrough("kind:%s" % k, k)
        trailing_nl = text.endswith("\n")
        body = text[:-1] if trailing_nl else text
        raw_lines = body.split("\n")
        lines = [_norm_line(l) for l in raw_lines]
        masked = cmd.masked or exit_code is None
        failing = masked or (exit_code is not None and exit_code != 0)
        ctx = Ctx(text, raw_lines, lines, trailing_nl, cmd, exit_code, failing)
        cand = _KINDS[k](ctx)
        if cand is None:
            return passthrough("format_mismatch:%s" % k, k)
        if cand.check == "nothing":
            return passthrough("nothing_to_drop:%s" % k, k)
        k = cand.kind
        # Gate 1: structure / exact counts.
        if cand.check == "lines":
            err = _structure_gate(lines, cand.text)
        elif cand.check == "raw_lines":
            err = _diff_gate(ctx, cand)
        elif cand.check == "grep":
            err = _verify_grep(ctx, cand.text)
        else:
            try:
                err = None if decode_json_output(cand.text) == cand.meta["canon"] else "json roundtrip"
            except Exception as exc:
                err = "json decode: %s" % exc
        if err:
            return passthrough("structure_gate:%s" % err, k)
        # Gate 2: anchors (must-keep classes re-extracted from raw).
        kept, total, missing = (0, 0, [])
        if cand.check in ("lines", "raw_lines", "grep"):
            ref = raw_lines if cand.check == "raw_lines" else lines
            kept, total, missing = _anchor_gate(k, ref, cand.text, cmd)
            if missing:
                return passthrough("anchor_gate", k, missing, kept, total)
        out = cand.text
        rid = None
        if cand.lossy:
            # Gate 3: secrets are never persisted -> no recall -> raw.
            if looks_secret(text):
                return passthrough("secret", k, (), kept, total)
            rid, _ = recall_id_for(raw_bytes)
            out = out + "\n" + _footer(rid)
        if trailing_nl:
            out += "\n"
        # Gate 4: net win in real tokens, everything we add included.
        raw_tok, out_tok, method = _count_pair(text, out)
        need = max(MIN_SAVED_TOKENS, int(math.ceil(MIN_SAVED_FRACTION * raw_tok)))
        if raw_tok - out_tok < need:
            r = passthrough("net_win:%d<%d" % (raw_tok - out_tok, need), k, (), kept, total)
            r.raw_tokens, r.out_tokens, r.method = raw_tok, raw_tok, method
            return r
        if cand.lossy:
            if not persist:
                return passthrough("no_persist", k, (), kept, total)
            stored, why = store_raw(raw_bytes, home)
            if stored is None:
                return passthrough(why, k, (), kept, total)
        return Result(out, k, True, "ok", raw_tok, out_tok, method, rid, kept, total, cand.lossy,
                      (time.perf_counter() - t0) * 1000)
    except Exception as exc:  # fail closed: never lose output
        return passthrough("internal_error:%s" % exc.__class__.__name__)


def compress_bytes(raw: bytes, command: str = "", exit_code: Optional[int] = None, **kw) -> Tuple[bytes, Result]:
    """Returns the exact bytes to emit (raw bytes on passthrough) and the Result."""
    res = compress(raw, command, exit_code, **kw)
    if not res.applied:
        return raw, res
    return res.text.encode("utf-8", "surrogateescape"), res


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="tokenme_compress",
                                 description="Fail-closed tool-output compressor (TokenMe prototype).")
    ap.add_argument("--command", default="", help="original command line (dispatch is on its argv)")
    ap.add_argument("--exit-code", type=int, default=None, help="exit status of the command, if known")
    ap.add_argument("--kind", default=None, help="force a kind (testing only)")
    ap.add_argument("--recall", metavar="ID", help="print a stored original, byte-exact")
    ap.add_argument("--lines", metavar="A:B", help="with --recall: 1-based inclusive line slice")
    ap.add_argument("--stats", action="store_true", help="print a JSON decision record on stderr")
    ap.add_argument("--home", default=None, help="state dir (default $TOKENME_HOME)")
    args = ap.parse_args(argv)
    out = sys.stdout.buffer
    if args.recall:
        try:
            data = recall(args.recall, args.lines, home=args.home)
        except (KeyError, ValueError) as exc:
            sys.stderr.write("tokenme recall: %s\n" % (exc.args[0] if exc.args else exc))
            return 2
        out.write(data)
        out.flush()
        return 0
    raw = sys.stdin.buffer.read()
    data, res = compress_bytes(raw, args.command, args.exit_code, home=args.home, kind=args.kind)
    out.write(data)
    out.flush()
    if args.stats:
        sys.stderr.write(json.dumps(res.as_dict(), sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
