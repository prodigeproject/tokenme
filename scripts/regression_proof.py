"""Regression-proof job (P0-1): every @regression("TM-xx") test must fail on
the v0.1.0 code with AssertionError and pass on HEAD.

How it works: HEAD's tests/ is copied next to the old tree's `tokenme/` and
`hooks/` (from `git archive <ref>`, or --old-tree DIR), and both trees are
probed in a child process with a sandboxed TOKENME_HOME/HOME. For each tagged
test the verdict is:

  proven       passes on HEAD, fails on the old tree with AssertionError
  vacuous      passes on both: it does not detect the bug       -> job fails
  not proven   errors on the old tree (ImportError, AttributeError,
               NameError, any other exception, skip, or not
               collected because its module failed to import)   -> job fails
  broken       does not pass on HEAD                            -> job fails

Map renamed APIs in tests/_compat.py so a test can reach its assertion on
the old tree. --census also considers untagged tests whose name contains
`tmNN` and only reports (exit 0); use it to find tests worth tagging.

Usage:
  python scripts/regression_proof.py [--ref v0.1.0 | --old-tree DIR]
                                     [--head-tree DIR] [--census] [--json FILE]
Exit codes: 0 all proven (or --census), 1 a tagged test is not proven,
2 usage or setup error. Python 3.8+, stdlib only, no network.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGRESSION_ATTR = "__tm_regression__"           # set by tests/_support.regression
_CENSUS = re.compile(r"(?i)(?:^|_)tm(\d{2,3})(?:_|$)")
_NOT_PROVEN_EXC = ("ImportError", "ModuleNotFoundError", "AttributeError", "NameError")
# Taken from the old ref: the product. Taken from HEAD: tests/ and the
# scripts/ tooling those tests drive (e.g. lint_source over the old files),
# the quality-guard evaluator and dev corpus the TM-05..07 tests read (P2-8),
# and the benchmark ticket texts the router tests route (TM-04, TM-21).
_OLD_PATHS = ("tokenme", "hooks", "bin", "skills", ".gitattributes", "pyproject.toml")
_HEAD_TOOL_DIRS = ("scripts", os.path.join("bench", "quality"),
                  os.path.join("benchmark", "provider_total"))
_SCRUB = ("TOKENME_HOME", "TOKENME_SESSION", "TOKENME_DISABLE", "TOKENME_DEBUG",
          "TOKENME_PYTHON", "TOKENME_DIR", "CLAUDE_CODE_SESSION_ID",
          "CLAUDE_SESSION_ID", "TERM_SESSION_ID", "PYTHONSTARTUP", "PYTHONHOME")


# --- probe (runs inside the tree under test) ---------------------------------

class _Recorder(unittest.TestResult):
    """Records one outcome per test id: pass, fail, error:<Exc>, skip."""

    def __init__(self):
        super().__init__()
        self.outcomes = {}
        self.holder_errors = []

    @staticmethod
    def _rank(outcome):
        # The worst outcome wins: error > fail > skip > pass (subtests).
        return 3 if outcome.startswith("error") else {"pass": 0, "skip": 1,
                                                       "fail": 2}[outcome]

    def _set(self, test, outcome):
        tid = test.id()
        prev = self.outcomes.get(tid)
        if prev is None or self._rank(outcome) > self._rank(prev):
            self.outcomes[tid] = outcome

    def _from_err(self, test, err):
        exc = err[0]
        if issubclass(exc, getattr(test, "failureException", AssertionError)):
            self._set(test, "fail")
        else:
            self._set(test, "error:" + exc.__name__)

    def addSuccess(self, test):
        self._set(test, "pass")

    def addFailure(self, test, err):
        self._set(test, "fail")

    def addError(self, test, err):
        if not hasattr(test, "_testMethodName"):     # setUpClass/module holder
            self.holder_errors.append({"where": str(test), "exc": err[0].__name__})
            return
        self._set(test, "error:" + err[0].__name__)

    def addSkip(self, test, reason):
        self._set(test, "skip")

    def addExpectedFailure(self, test, err):
        self._set(test, "pass")

    def addUnexpectedSuccess(self, test):
        self._set(test, "fail")

    def addSubTest(self, test, subtest, err):
        if err is None:
            self._set(test, "pass")
        else:
            self._from_err(test, err)


def _flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            for x in _flatten(t):
                yield x
        else:
            yield t


def _tag(test, census):
    name = getattr(test, "_testMethodName", "")
    meth = getattr(test, name, None)
    tm = getattr(meth, REGRESSION_ATTR, None)
    if tm is None and census:
        m = _CENSUS.search(name)
        if m:
            tm = "TM-%02d" % int(m.group(1))
    return tm


def probe(tree, tests_dir, census, out_path):
    tree = os.path.abspath(tree)
    tdir = os.path.join(tree, tests_dir)
    sys.path.insert(0, tree)
    sys.path.insert(0, tdir)
    os.chdir(tree)
    suite = unittest.defaultTestLoader.discover(tdir, top_level_dir=tdir)
    selected, import_errors = [], {}
    for t in _flatten(suite):
        if type(t).__name__ == "_FailedTest":
            res = unittest.TestResult()
            t.run(res)
            errs = res.errors or res.failures
            exc = "Error"
            if errs:
                m = re.findall(r"^(\w+(?:\.\w+)*):", errs[0][1], re.M)
                exc = m[-1].rsplit(".", 1)[-1] if m else "Error"
            import_errors[t._testMethodName] = exc
            continue
        tm = _tag(t, census)
        if tm:
            selected.append((t, tm))
    result = _Recorder()
    stream = io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = stream
    try:
        unittest.TestSuite([t for t, _ in selected]).run(result)
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    tests = {}
    for t, tm in selected:
        tests[t.id()] = {"tm": tm, "outcome": result.outcomes.get(
            t.id(), "error:" + (result.holder_errors[0]["exc"]
                                if result.holder_errors else "NotRun"))}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"tests": tests, "import_errors": import_errors,
                   "holder_errors": result.holder_errors}, fh, indent=1)
    return 0


# --- driver -----------------------------------------------------------------

def _env(base):
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        d = os.path.join(base, var.lower())
        os.makedirs(d, exist_ok=True)
        env[var] = d
    env["TOKENME_HOME"] = os.path.join(base, "tokenme-home")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    return env


def _run_probe(label, tree, tests_dir, census, work, timeout):
    out = os.path.join(work, "probe-%s.json" % label)
    argv = [sys.executable, os.path.abspath(__file__), "--probe", tree,
            "--tests-dir", tests_dir, "--probe-out", out]
    if census:
        argv.append("--census")
    sandbox = tempfile.mkdtemp(prefix="sbx-", dir=work)
    r = subprocess.run(argv, cwd=tree, env=_env(sandbox), stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if r.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("probe failed in %s (rc %s): %s" % (
            tree, r.returncode, r.stderr.decode("utf-8", "replace")[-2000:]))
    with open(out, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _git_archive(ref, dest):
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git not found; pass --old-tree")
    r = subprocess.run([git, "-C", ROOT, "rev-parse", "--verify", "--quiet",
                        ref + "^{commit}"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("ref %r not found. Create the v0.1.0 tag (see "
                           "docs/RELEASE_CHECKLIST.md) or pass --ref/--old-tree" % ref)
    r = subprocess.run([git, "-C", ROOT, "ls-tree", "--name-only", ref],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    present = set(r.stdout.decode("utf-8", "replace").split())
    paths = [p for p in _OLD_PATHS if p in present]
    if "tokenme" not in paths:
        raise RuntimeError("ref %r has no tokenme/ package" % ref)
    r = subprocess.run([git, "-C", ROOT, "archive", "--format=tar", ref, "--"]
                       + paths, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=300)
    if r.returncode != 0:
        raise RuntimeError("git archive failed: " + r.stderr.decode("utf-8", "replace"))
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
        for m in tar.getmembers():
            if m.name.startswith(("/", "..")) or ".." in m.name.split("/"):
                raise RuntimeError("unsafe path in archive: " + m.name)
        if hasattr(tarfile, "data_filter"):     # 3.12+ and recent 3.8-3.11
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)


def _copytree(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def classify(head, old):
    """[(test_id, tm, verdict, detail)] for every test selected on HEAD."""
    rows = []
    for tid, info in sorted(head["tests"].items()):
        tm, h = info["tm"], info["outcome"]
        if h != "pass":
            rows.append((tid, tm, "broken", "HEAD: " + h))
            continue
        o = old["tests"].get(tid, {}).get("outcome")
        if o is None:
            module = tid.rsplit(".", 2)[0]
            exc = old["import_errors"].get(module)
            detail = ("module import failed on old tree: " + exc) if exc else \
                "not collected on old tree"
            rows.append((tid, tm, "not proven", detail))
        elif o == "fail":
            rows.append((tid, tm, "proven", "AssertionError on old tree"))
        elif o == "pass":
            rows.append((tid, tm, "vacuous", "passes on old tree"))
        elif o.startswith("error:"):
            exc = o.split(":", 1)[1]
            why = "" if exc in _NOT_PROVEN_EXC else " (only AssertionError proves)"
            rows.append((tid, tm, "not proven", exc + " on old tree" + why))
        else:
            rows.append((tid, tm, "not proven", o + " on old tree"))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="Prove @regression tests on an old tree.")
    ap.add_argument("--ref", default="v0.1.0", help="git ref of the old code")
    ap.add_argument("--old-tree", help="directory holding the old tokenme/ (skips git)")
    ap.add_argument("--head-tree", default=ROOT, help="tree whose tests/ is used")
    ap.add_argument("--tests-dir", default="tests")
    ap.add_argument("--census", action="store_true",
                    help="also probe untagged tmNN-named tests; report only")
    ap.add_argument("--json", metavar="FILE", help="write verdicts as JSON")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--probe", help=argparse.SUPPRESS)
    ap.add_argument("--probe-out", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.probe:
        return probe(args.probe, args.tests_dir, args.census, args.probe_out)

    head_tree = os.path.abspath(args.head_tree)
    work = tempfile.mkdtemp(prefix="tokenme-regproof-")
    try:
        old_tree = os.path.join(work, "old")
        try:
            if args.old_tree:
                _copytree(os.path.abspath(args.old_tree), old_tree)
            else:
                os.makedirs(old_tree)
                _git_archive(args.ref, old_tree)
            for d in (args.tests_dir,) + _HEAD_TOOL_DIRS:
                src = os.path.join(head_tree, d)
                shutil.rmtree(os.path.join(old_tree, d), ignore_errors=True)
                if os.path.isdir(src):
                    _copytree(src, os.path.join(old_tree, d))
            head = _run_probe("head", head_tree, args.tests_dir, args.census,
                              work, args.timeout)
            old = _run_probe("old", old_tree, args.tests_dir, args.census,
                             work, args.timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print("regression_proof: error: %s" % exc, file=sys.stderr)
            return 2
        rows = classify(head, old)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    for tid, tm, verdict, detail in rows:
        print("%-10s %-7s %s  (%s)" % (verdict, tm, tid, detail))
    counts = {}
    for r in rows:
        counts[r[2]] = counts.get(r[2], 0) + 1
    print("regression_proof: %d tagged test(s): %s" % (
        len(rows), ", ".join("%s %d" % kv for kv in sorted(counts.items())) or "none"))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump([dict(zip(("test", "tm", "verdict", "detail"), r)) for r in rows],
                      fh, indent=1)
    if args.census:
        return 0
    return 0 if all(r[2] == "proven" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
