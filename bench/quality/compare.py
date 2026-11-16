"""P2-8: run free security linters on the labelled quality corpus.

Comparators (external dev tools: never vendored, never runtime dependencies,
never installed by this script):

  bandit   (Apache-2.0)  python files      bandit -f json -q FILES
  ruff     (MIT)         python files      ruff check --isolated --select S ...
  semgrep  (OSS, LGPL)   every file        semgrep scan --config RULES ...

A tool that is not on PATH (or named by TOKENME_BANDIT / TOKENME_RUFF /
TOKENME_SEMGREP) is recorded as "not_run" with the reason; nothing is faked.
semgrep runs only with a local, pinned rule pack: TOKENME_SEMGREP_RULES must
point at a checkout of the public semgrep-rules repository (its git commit is
recorded). Registry configs (p/...) would download rules, so they are refused.

Each case's AFTER files are scanned in a temp dir, and only findings on the
AFTER lines a 3-line-context unified diff against the BEFORE file shows
count: the added or replaced lines plus the context around each change. The
context matters for removals: a pure deletion changes no AFTER line, so
counting changed lines only would give every comparator 0% removed-recall by
construction. A case is flagged by a tool when at least one such finding
exists.

Usage:
  python bench/quality/compare.py [--corpus DIR] [--out FILE] [--tools ruff,bandit,semgrep]

The output (default bench/quality/results/comparators.json) is committed;
bench/quality/decide.py reads it. Output is deterministic: no timestamps.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import evallib  # noqa: E402

TOOLS = ("bandit", "ruff", "semgrep")
DEFAULT_OUT = os.path.join(HERE, "results", "comparators.json")
RUFF_SELECT = "S"


def _exe(tool: str) -> str | None:
    env = os.environ.get("TOKENME_" + tool.upper())
    if env:
        return env if os.path.exists(env) else None
    return shutil.which(tool)


# Rule folders of the semgrep-rules checkout. Passing the checkout root also
# loads repository housekeeping YAML (.github/stale.yml), which semgrep
# rejects as an invalid rule: the whole scan then exits 7 with no results.
SEMGREP_LANG_DIRS = ("python", "javascript", "typescript", "go", "rust", "ruby",
                     "java", "generic")


def semgrep_configs(rules: str) -> list:
    """--config arguments: each language folder of the checkout that exists,
    or the path itself when it holds no language folders (a single rule
    file or a pre-filtered pack)."""
    dirs = [os.path.join(rules, d) for d in SEMGREP_LANG_DIRS
            if os.path.isdir(os.path.join(rules, d))]
    out: list = []
    for d in dirs or [rules]:
        out += ["--config", d]
    return out


def _version(cmd: list) -> str:
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return "unknown (%s)" % exc.__class__.__name__
    lines = out.stdout.decode("utf-8", "replace").strip().splitlines()
    return lines[0].strip() if lines else "unknown"


def _git_commit(path: str) -> str:
    try:
        out = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.decode("ascii", "replace").strip() or "unknown"


def tool_status(tool: str) -> dict:
    exe = _exe(tool)
    if exe is None:
        return {"status": "not_run", "reason": "%s not found on PATH or TOKENME_%s" % (tool, tool.upper())}
    info = {"status": "ok", "version": _version([exe, "--version"])}
    if tool == "ruff":
        info["rules"] = "--select %s (flake8-bandit port)" % RUFF_SELECT
    elif tool == "bandit":
        info["rules"] = "default plugin set"
    else:
        rules = os.environ.get("TOKENME_SEMGREP_RULES", "")
        if not rules or not os.path.isdir(rules):
            return {"status": "not_run",
                    "reason": "TOKENME_SEMGREP_RULES must name a local semgrep-rules checkout"}
        info["rules"] = "semgrep-rules@" + _git_commit(rules)
    info["exe"] = exe
    return info


def _run_json(cmd: list, cwd: str):
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=600)
    text = proc.stdout.decode("utf-8", "replace").strip()
    if not text:
        if proc.returncode not in (0, 1):
            raise RuntimeError("%s failed (%d): %s" % (cmd[0], proc.returncode,
                                                       proc.stderr.decode("utf-8", "replace")[:300]))
        return None
    data = json.loads(text)
    # semgrep writes valid JSON (results: []) even when it aborts on a bad
    # rule; counting that as "no findings" scored it 0% on every case.
    if proc.returncode not in (0, 1):
        errs = data.get("errors") if isinstance(data, dict) else None
        raise RuntimeError("%s failed (%d): %s" % (cmd[0], proc.returncode,
                                                   json.dumps(errs)[:300]))
    return data


def _norm(path: str, root: str) -> str:
    p = os.path.normpath(os.path.join(root, path)) if not os.path.isabs(path) else path
    return os.path.relpath(p, root).replace(os.sep, "/")


def scan(tool: str, info: dict, files: list, root: str) -> list:
    """Findings as {file, line, rule} for the given relative paths."""
    exe = info["exe"]
    py = [f for f in files if f.endswith(".py")]
    out = []
    if tool == "ruff":
        if not py:
            return out
        data = _run_json([exe, "check", "--isolated", "--no-cache", "--select", RUFF_SELECT,
                          "--output-format", "json", "--exit-zero"] + py, root) or []
        for f in data:
            out.append({"file": _norm(f["filename"], root), "line": f["location"]["row"],
                        "rule": f.get("code") or "?"})
    elif tool == "bandit":
        if not py:
            return out
        data = _run_json([exe, "-f", "json", "-q"] + py, root) or {}
        for f in data.get("results", []):
            out.append({"file": _norm(f["filename"], root), "line": f["line_number"],
                        "rule": f.get("test_id", "?")})
    else:
        data = _run_json([exe, "scan"] + semgrep_configs(os.environ["TOKENME_SEMGREP_RULES"])
                         + ["--json", "--metrics=off", "--disable-version-check", "--quiet"]
                         + files, root) or {}
        for f in data.get("results", []):
            out.append({"file": _norm(f["path"], root), "line": f["start"]["line"],
                        "rule": f.get("check_id", "?")})
    return out


def run(corpus: str, tools: list) -> dict:
    cases = evallib.load_corpus(corpus)
    status = {t: tool_status(t) for t in TOOLS}
    for t in TOOLS:
        if t not in tools and status[t]["status"] == "ok":
            status[t] = {"status": "not_run", "reason": "not selected"}
    active = [t for t in TOOLS if status[t]["status"] == "ok"]
    per_case = {}
    for c in cases:
        row = {}
        with tempfile.TemporaryDirectory(prefix="tm-qcmp-") as tmp:
            changed = {}
            for rel in c["files"]:
                before, after = evallib.read_pair(c, rel, corpus)
                dst = os.path.join(tmp, *rel.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "w", encoding="utf-8", newline="") as fh:
                    fh.write(after)
                changed[rel] = evallib.diff_window_after_lines(before, after)
            for t in active:
                found = scan(t, status[t], list(c["files"]), tmp)
                kept = [f for f in found if f["line"] in changed.get(f["file"], ())]
                row[t] = sorted(kept, key=lambda f: (f["file"], f["line"], f["rule"]))
        per_case[c["id"]] = row
    for t in active:
        status[t].pop("exe", None)
    return {"schema": 1, "corpus": os.path.relpath(corpus, evallib.ROOT).replace(os.sep, "/"),
            "corpus_sha256": evallib.corpus_digest(corpus),
            "counted": "findings on AFTER lines inside the 3-line-context diff hunks",
            "tools": status, "cases": per_case}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--corpus", default=evallib.DEV)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--tools", default=",".join(TOOLS))
    args = ap.parse_args(argv)
    tools = [t.strip() for t in args.tools.split(",") if t.strip()]
    bad = [t for t in tools if t not in TOOLS]
    if bad:
        print("unknown tool(s): %s" % ", ".join(bad), file=sys.stderr)
        return 2
    result = run(args.corpus, tools)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    for t in TOOLS:
        s = result["tools"][t]
        print("%-8s %s" % (t, s.get("version") if s["status"] == "ok" else "not run: " + s["reason"]))
    print("wrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
