"""Mutation ratchet (P0-1, TM-30): targeted and random mutants, stdlib only.

Each mutant is applied to a scratch copy of the repository: every file git
tracks or would track (`git ls-files -co --exclude-standard`), or, without
git, the whole tree minus .git, virtualenvs and caches. The suite reads docs/,
.github/, bench/, benchmark/ and CLAIMS.md, so a partial copy cannot pass
unmutated. The test suite then runs there with sys.executable and a sandboxed TOKENME_HOME/HOME. A mutant is
killed when the suite fails or times out, and survives when it passes.

  --targeted   the audit's 18 mutants in tests/mutation/targeted_mutants.json
               (exact find/replace, which must match exactly once).
               --mutants FILE reads another file of the same format, e.g.
               the P0-6 invariant mutants in invariant_mutants.json.
  --random N   N mutants drawn with --seed from an AST walk of --modules:
               compare-op swap, boolean flip, constant change, guard deletion,
               return change, and regex-alternative deletion. Edits are made
               on source spans, so formatting is kept and Python 3.8 works.

The unmutated copy runs first and must pass. --no-baseline skips it for local
debugging only: with a failing suite every mutant, even a no-op, counts as killed.
--min-killed K / --min-score S turn the run into a gate: exit 1 below it.

Usage:
  python tests/mutation/run_mutants.py --targeted [--fast] [--only ID ...]
  python tests/mutation/run_mutants.py --targeted --mutants tests/mutation/invariant_mutants.json
  python tests/mutation/run_mutants.py --random 40 --seed 1 [--modules ...]
  [--json FILE] [--timeout SEC] [--min-killed K] [--min-score S] [--list]
Exit codes: 0 ok, 1 gate missed or baseline failed, 2 usage or setup error.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TARGETED = os.path.join(ROOT, "tests", "mutation", "targeted_mutants.json")
# Never copied: VCS data, virtualenvs, caches and build output.
SKIP_DIRS = {".git", ".hg", ".venv", "venv", "env", "__pycache__", ".tox", ".nox",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", "build", "dist",
             "node_modules", ".mut-home"}
DEFAULT_MODULES = ("tokenme/tracker.py", "tokenme/_lock.py", "tokenme/_hook.py",
                   "tokenme/context.py", "tokenme/quality.py")
_SCRUB = ("TOKENME_HOME", "TOKENME_SESSION", "TOKENME_DISABLE", "TOKENME_DEBUG",
          "TOKENME_PYTHON", "TOKENME_DIR", "TOKENME_STRESS", "CLAUDE_CODE_SESSION_ID",
          "CLAUDE_SESSION_ID", "TERM_SESSION_ID", "PYTHONSTARTUP", "PYTHONHOME")
_RE_FUNCS = {"compile", "search", "match", "fullmatch", "findall", "finditer",
             "sub", "subn", "split"}
_CMP_SWAP = {ast.Lt: "<=", ast.LtE: "<", ast.Gt: ">=", ast.GtE: ">",
             ast.Eq: "!=", ast.NotEq: "==", ast.In: "not in", ast.NotIn: "in",
             ast.Is: "is not", ast.IsNot: "is"}


# --- mutant generation -------------------------------------------------------

def _offsets(src):
    """Absolute offset of each line start (1-based line numbers)."""
    starts, pos = [0, 0], 0
    for line in src.splitlines(True):
        pos += len(line)
        starts.append(pos)
    return starts


def _span(node, starts, src):
    # col_offset is in UTF-8 bytes; convert per line.
    def at(line, col):
        text = src[starts[line]:starts[line + 1]]
        return starts[line] + len(text.encode("utf-8")[:col].decode("utf-8", "replace"))
    return at(node.lineno, node.col_offset), at(node.end_lineno, node.end_col_offset)


def _drop_alternative(pattern):
    """Pattern with its first alternative at the shallowest depth removed."""
    depth, i, in_class, bars, stack = 0, 0, False, [], []
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "(":
            stack.append(i)
            depth += 1
        elif c == ")" and stack:
            stack.pop()
            depth -= 1
        elif c == "|":
            bars.append((depth, i, stack[-1] if stack else -1))
        i += 1
    if not bars:
        return None
    d = min(b[0] for b in bars)
    _, bar, open_at = next(b for b in bars if b[0] == d)
    start = 0
    if open_at >= 0:
        start = open_at + 1
        m = re.match(r"\?(?:[:=!>]|<[=!]|P<\w+>|<\w+>)", pattern[start:])
        if m:
            start += m.end()
    # Delete the group's first alternative: from the group start (after any
    # `(?:`-style prefix) up to and including its first bar.
    return pattern[:start] + pattern[bar + 1:]


def candidates(rel, src):
    """[(rel, start, end, replacement, kind, line)] for one module."""
    tree = ast.parse(src)
    starts = _offsets(src)
    out = []
    regex_consts = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in _RE_FUNCS and node.args \
                    and isinstance(f.value, ast.Name) and f.value.id == "re":
                regex_consts.add(id(node.args[0]))
    for node in ast.walk(tree):
        seg = lambda n: ast.get_source_segment(src, n)  # noqa: E731
        if isinstance(node, ast.Compare) and len(node.ops) == 1 \
                and type(node.ops[0]) in _CMP_SWAP:
            left, right = seg(node.left), seg(node.comparators[0])
            if left is not None and right is not None:
                new = "%s %s %s" % (left, _CMP_SWAP[type(node.ops[0])], right)
                out.append((node, new, "compare"))
        elif isinstance(node, ast.BoolOp):
            parts = [seg(v) for v in node.values]
            if all(p is not None for p in parts):
                op = " or " if isinstance(node.op, ast.And) else " and "
                out.append((node, op.join("(%s)" % p for p in parts), "boolean"))
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, bool):
                out.append((node, repr(not v), "boolean"))
            elif isinstance(v, int):
                out.append((node, repr(v + 1), "constant"))
            elif isinstance(v, str) and id(node) in regex_consts:
                new = _drop_alternative(v)
                if new is not None and new != v:
                    out.append((node, repr(new), "regex"))
        elif isinstance(node, (ast.If, ast.While)) and not isinstance(node.test, ast.Constant):
            out.append((node.test, "False", "guard"))
        elif isinstance(node, ast.Return) and node.value is not None \
                and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            out.append((node.value, "None", "return"))
    result = []
    for node, new, kind in out:
        if getattr(node, "end_lineno", None) is None:
            continue
        a, b = _span(node, starts, src)
        if src[a:b] == new:
            continue
        mutated = src[:a] + new + src[b:]
        try:
            ast.parse(mutated)
        except SyntaxError:
            continue
        result.append({"id": "%s:%d:%s" % (rel, node.lineno, kind), "file": rel,
                       "start": a, "end": b, "replace": new, "kind": kind,
                       "line": node.lineno, "original": src[a:b][:80]})
    result.sort(key=lambda m: (m["start"], m["kind"]))
    return result


def random_mutants(modules, n, seed):
    pool = []
    for rel in modules:
        with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
            pool.extend(candidates(rel, fh.read()))
    rng = random.Random(seed)
    picked = rng.sample(pool, min(n, len(pool)))
    for m in picked:
        m["id"] = "%s#%d" % (m["id"], m["start"])
    return picked, len(pool)


def load_targeted(only=None, path=None):
    with open(path or TARGETED, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    ms = doc["mutants"]
    if only:
        unknown = set(only) - {m["id"] for m in ms}
        if unknown:
            raise ValueError("unknown mutant id(s): " + ", ".join(sorted(unknown)))
        ms = [m for m in ms if m["id"] in only]
    return ms


# --- running -----------------------------------------------------------------

_FILES = None


def _git_files():
    """Tracked plus untracked-not-ignored files, or None without git."""
    try:
        r = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "-co", "--exclude-standard"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [f for f in r.stdout.decode("utf-8", "surrogateescape").split("\0") if f]


def _walk_files():
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        for f in filenames:
            if not f.endswith((".pyc", ".pyo")):
                out.append(os.path.relpath(os.path.join(dirpath, f), ROOT))
    return out


def repo_files():
    """Relative paths of the files each scratch tree gets (computed once)."""
    global _FILES
    if _FILES is None:
        files = _git_files()
        if files is None:
            files = _walk_files()
        keep = []
        for rel in files:
            parts = set(re.split(r"[\/]", rel))
            if parts & SKIP_DIRS or rel.endswith((".pyc", ".pyo")):
                continue
            # ls-files -c lists index entries deleted from the working tree.
            if os.path.isfile(os.path.join(ROOT, rel)):
                keep.append(rel)
        _FILES = sorted(keep)
    return _FILES


def _copy_tree(dest):
    for rel in repo_files():
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), target)


def apply_mutant(tree, m):
    path = os.path.join(tree, m["file"])
    with open(path, "r", encoding="utf-8", newline="") as fh:
        src = fh.read()
    if "find" in m:
        if src.count(m["find"]) != 1:
            raise ValueError("%s: 'find' occurs %d times in %s"
                             % (m["id"], src.count(m["find"]), m["file"]))
        new = src.replace(m["find"], m["replace"], 1)
    else:
        new = src[:m["start"]] + m["replace"] + src[m["end"]:]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(new)


def _env(tree, extra):
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    home = os.path.join(tree, ".mut-home")
    for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        d = os.path.join(home, var.lower())
        os.makedirs(d, exist_ok=True)
        env[var] = d
    env["TOKENME_HOME"] = os.path.join(home, "tokenme-home")
    env["PYTHONPATH"] = tree
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra or {})
    return env


def _kill_tree(proc):
    """Kill the suite and every child it spawned (hooks, shells, workers)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=60)
        else:
            os.killpg(proc.pid, 9)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
        proc.wait(timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def run_suite(tree, tests=None, env=None, timeout=900):
    """('pass'|'fail'|'timeout', seconds)."""
    # Named tests (module.Class.method) resolve from tests/, like discover.
    argv = [sys.executable, "-m", "unittest"]
    argv += list(tests) if tests else ["discover", "-s", "tests"]
    cwd = os.path.join(tree, "tests") if tests else tree
    # Output goes to a file, not a pipe: a grandchild that inherits a pipe
    # would keep the read blocked after a timeout kill.
    log = open(os.path.join(tree, ".mut-suite.log"), "wb")
    kwargs = {} if os.name == "nt" else {"start_new_session": True}
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=_env(tree, env),
                                stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, **kwargs)
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            return "timeout", time.monotonic() - t0
    finally:
        log.close()
    return ("pass" if rc == 0 else "fail"), time.monotonic() - t0


def run_one(m, fast, timeout, work):
    tree = tempfile.mkdtemp(prefix="mut-", dir=work)
    try:
        _copy_tree(tree)
        try:
            apply_mutant(tree, m)
        except ValueError as exc:
            return {"id": m["id"], "status": "invalid", "detail": str(exc), "seconds": 0.0}
        tests = m.get("killed_by") if fast else None
        outcome, secs = run_suite(tree, tests or None, m.get("env"), timeout)
        status = "survived" if outcome == "pass" else "killed"
        return {"id": m["id"], "status": status, "detail": outcome,
                "seconds": round(secs, 1)}
    finally:
        shutil.rmtree(tree, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--targeted", action="store_true")
    mode.add_argument("--random", type=int, metavar="N")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--modules", nargs="+", default=list(DEFAULT_MODULES))
    ap.add_argument("--only", nargs="+", metavar="ID")
    ap.add_argument("--mutants", metavar="FILE",
                    help="targeted mutant file (default: targeted_mutants.json)")
    ap.add_argument("--fast", action="store_true",
                    help="run only each mutant's killed_by tests when listed")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--no-baseline", action="store_true",
                    help="skip the unmutated run (debugging only; scores are then meaningless)")
    ap.add_argument("--list", action="store_true", help="print mutants and exit")
    ap.add_argument("--json", metavar="FILE")
    ap.add_argument("--min-killed", type=int)
    ap.add_argument("--min-score", type=float)
    args = ap.parse_args(argv)
    try:
        if args.targeted:
            mutants, pool = load_targeted(args.only, args.mutants), None
        else:
            mutants, pool = random_mutants(args.modules, args.random, args.seed)
    except (OSError, ValueError, SyntaxError) as exc:
        print("run_mutants: error: %s" % exc, file=sys.stderr)
        return 2
    if args.list:
        for m in mutants:
            print(m["id"], m.get("intent") or m.get("original", ""))
        return 0
    work = tempfile.mkdtemp(prefix="tokenme-mutants-")
    report = {"mode": "targeted" if args.targeted else "random", "seed": args.seed,
              "pool": pool, "python": sys.version.split()[0], "results": []}
    try:
        if not args.no_baseline:
            tree = tempfile.mkdtemp(prefix="base-", dir=work)
            _copy_tree(tree)
            outcome, secs = run_suite(tree, timeout=args.timeout)
            shutil.rmtree(tree, ignore_errors=True)
            print("baseline (unmutated): %s (%.1fs)" % (outcome, secs), flush=True)
            if outcome != "pass":
                print("run_mutants: the unmutated suite does not pass; no score",
                      file=sys.stderr)
                return 1
        for m in mutants:
            res = run_one(m, args.fast, args.timeout, work)
            report["results"].append(res)
            print("%-9s %-40s %s %.1fs" % (res["status"], res["id"], res["detail"],
                                           res["seconds"]), flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    total = len(report["results"])
    killed = sum(1 for r in report["results"] if r["status"] == "killed")
    invalid = sum(1 for r in report["results"] if r["status"] == "invalid")
    report.update(killed=killed, total=total, invalid=invalid,
                  score=round(killed / total, 4) if total else 0.0)
    print("killed %d/%d (score %.2f)%s" % (killed, total, report["score"],
          ", %d invalid" % invalid if invalid else ""))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
            fh.write("\n")
    if invalid:
        return 1
    if args.min_killed is not None and killed < args.min_killed:
        print("run_mutants: gate missed: %d < %d killed" % (killed, args.min_killed),
              file=sys.stderr)
        return 1
    if args.min_score is not None and report["score"] < args.min_score:
        print("run_mutants: gate missed: score %.2f < %.2f" % (report["score"],
              args.min_score), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
