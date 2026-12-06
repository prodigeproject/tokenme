"""Deterministic cell scoring for scored packs (P2-3).

  python bench/score/score.py --pack dev --task rtk_errors \
      --workspace DIR [--message-file FILE] [--json]

A cell is solved only if every gate passes:

  hidden_tests       each `python` hidden test runs after the session, in a
                     copy of the workspace, from a temp dir outside it (the
                     tests are never in the workspace); exit 0 passes
  returned_message   bench/score/prose.py on the message the session
                     returned (transcript/JSONL), not FINAL_RESPONSE.md
  fixture_integrity  every `readonly` file still has the sha256 it had when
                     the workspace was built; else 'fixture_modified'
  diff_hygiene       added source LOC within max_added_loc, no new files
                     outside allow_new_files, no deleted files, no new
                     dependency manifest or third-party import
  swebench           public tasks: the official SWE-bench grader (needs
                     TOKENME_SWEBENCH_PYTHON, Docker and Linux; without them
                     the gate fails with 'swebench_grader_unavailable')

The baseline is recomputed from the pack (workspaces are deterministic), so
scoring needs only the pack, the workspace after the session and the
returned message. No LLM judge takes part in any gate; one may be used only
as an exploratory aid whose output is never reported.

Exit codes: 0 solved, 1 not solved, 2 usage error. Dev tooling (3.10+).
"""
from __future__ import annotations

import argparse
import ast
import difflib
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
for _p in (HERE, os.path.join(BENCH, "tasks"), BENCH):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import packlib  # noqa: E402
import prose  # noqa: E402

GATES = ("hidden_tests", "returned_message", "fixture_integrity", "diff_hygiene", "swebench")
SOURCE_EXT = (".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb", ".sh")
DEFAULT_ALLOW_NEW = ("FINAL_RESPONSE.md", "test_*.py", "*_test.py", "tests/*", "*/tests/*")
DEPENDENCY_FILES = ("requirements*.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile",
                    "Pipfile.lock", "poetry.lock", "package.json", "package-lock.json",
                    "yarn.lock", "pnpm-lock.yaml", "go.mod", "Cargo.toml")
SWEBENCH_ENV = "TOKENME_SWEBENCH_PYTHON"

# Ceiling rule (P2-3): the Normal arm's dev-pack pass rate at k=3 must sit in
# [0.60, 0.95]; above it, harder hidden cases are added before the freeze.
CEILING_LOW, CEILING_HIGH = 0.60, 0.95

_HARNESS = ("import os, sys\n"
            "WORK = os.path.abspath(sys.argv[1])\n"
            "sys.path.insert(0, WORK)\n"
            "os.chdir(WORK)\n")


def ceiling_status(pass_rate):
    if pass_rate > CEILING_HIGH:
        return "at_ceiling"
    if pass_rate < CEILING_LOW:
        return "too_hard"
    return "ok"


# --------------------------------------------------------------------------
# Gates
# --------------------------------------------------------------------------

def run_python_test(test, workspace, timeout=None):
    """(passed, detail) of one hidden python test on a copy of *workspace*."""
    tmp = tempfile.mkdtemp(prefix="tm-hidden-")
    try:
        work = os.path.join(tmp, "ws")
        shutil.copytree(workspace, work, ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", ".pytest_cache", ".git"))
        script = os.path.join(tmp, "hidden_test.py")
        with open(script, "w", encoding="utf-8", newline="\n") as f:
            f.write(_HARNESS + test["code"])
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "TOKENME_"))}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run([sys.executable, "-I", "-B", script, work], cwd=tmp, env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,
                                  timeout=timeout or test.get("timeout_s", 60))
        except subprocess.TimeoutExpired:
            return False, "timeout"
        if proc.returncode == 0:
            return True, ""
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        return False, tail[0][:200]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _code_lines(text):
    return [ln for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith(("#", "//"))]


def added_loc(before, after):
    """Lines added (non-blank, non-comment) going from *before* to *after*."""
    a, b = _code_lines(before), _code_lines(after)
    n = 0
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("insert", "replace"):
            n += j2 - j1
    return n


def _is_test_path(rel):
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or \
        "tests" in rel.split("/")[:-1]


def _imports(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module.split(".")[0])
    return out


def diff_hygiene(task, workspace, baseline_files, after):
    reasons = []
    fc = task.get("format_constraints", {})
    allow_new = list(fc.get("allow_new_files", DEFAULT_ALLOW_NEW))
    new = sorted(set(after) - set(baseline_files))
    gone = sorted(set(baseline_files) - set(after))
    for rel in new:
        if not any(fnmatch.fnmatchcase(rel, p) for p in allow_new):
            reasons.append("new_file:%s" % rel)
    for rel in gone:
        if rel not in packlib.readonly_paths(task, [rel]):
            reasons.append("file_deleted:%s" % rel)
    loc = 0
    local = {rel.split("/")[0].split(".")[0] for rel in after}
    base_imports = set()
    for rel, text in baseline_files.items():
        if rel.endswith(".py"):
            base_imports |= _imports(text)
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    new_deps = set()
    for rel in after:
        if rel in baseline_files and after[rel] == packlib.sha256_bytes(
                baseline_files[rel].encode("utf-8")):
            continue
        name = rel.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatchcase(name, p) for p in DEPENDENCY_FILES):
            new_deps.add("manifest:%s" % rel)
        if not rel.endswith(SOURCE_EXT) or _is_test_path(rel):
            continue
        text = _read_text(os.path.join(workspace, *rel.split("/")))
        if text is None:
            continue
        loc += added_loc(baseline_files.get(rel, ""), text)
        if rel.endswith(".py"):
            for mod in _imports(text) - base_imports - local - stdlib:
                new_deps.add("import:%s" % mod)
    if not fc.get("allow_new_dependencies", False):
        reasons.extend("new_dependency:%s" % d for d in sorted(new_deps))
    limit = fc.get("max_added_loc")
    if limit is not None and loc > limit:
        reasons.append("added_loc:%d>%d" % (loc, limit))
    return reasons, {"added_loc": loc, "new_files": new, "deleted_files": gone,
                     "new_dependencies": sorted(new_deps)}


def fixture_integrity(task, baseline_hashes, after):
    reasons = []
    for rel in packlib.readonly_paths(task, list(baseline_hashes)):
        if after.get(rel) != baseline_hashes[rel]:
            reasons.append("fixture_modified:%s" % rel)
    return reasons


def allowed_text(task, baseline_files):
    """Text a message may take numbers from: the prompt and the workspace."""
    return task["prompt"] + "\n" + "\n".join(baseline_files[k] for k in sorted(baseline_files))


def swebench_gate(test, workspace, timeout=3600):
    """The official SWE-bench grader, when one is configured. Stub otherwise."""
    py = os.environ.get(SWEBENCH_ENV)
    if not py:
        return False, "swebench_grader_unavailable"
    tmp = tempfile.mkdtemp(prefix="tm-swebench-")
    try:
        diff = subprocess.run(["git", "-C", workspace, "diff", "HEAD"], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=120)
        if diff.returncode != 0:
            return False, "swebench_no_git_diff"
        preds = os.path.join(tmp, "predictions.jsonl")
        with open(preds, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"instance_id": test["instance_id"],
                                "model_name_or_path": "tokenme-bench",
                                "model_patch": diff.stdout.decode("utf-8", "replace")}) + "\n")
        run_id = "tm-%s" % os.urandom(4).hex()
        proc = subprocess.run([py, "-m", "swebench.harness.run_evaluation",
                               "--dataset_name", test.get("dataset", "princeton-nlp/SWE-bench_Verified"),
                               "--predictions_path", preds, "--instance_ids", test["instance_id"],
                               "--max_workers", "1", "--run_id", run_id], cwd=tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, timeout=timeout)
        reports = [os.path.join(tmp, n) for n in os.listdir(tmp)
                   if n.endswith(".json") and run_id in n]
        if proc.returncode != 0 or not reports:
            return False, "swebench_grader_error"
        with open(reports[0], encoding="utf-8") as f:
            resolved = json.load(f).get("resolved_ids", [])
        return test["instance_id"] in resolved, "" if test["instance_id"] in resolved \
            else "swebench_unresolved"
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return False, "swebench_grader_error:%s" % type(exc).__name__
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# One cell
# --------------------------------------------------------------------------

def score_cell(task, workspace, message, timeout=None, delivered=None):
    """{solved, gates: {gate: {pass, reasons}}, reasons, hygiene}.

    *delivered* is {relpath: text} of files the host adapter wrote into the
    workspace before the session (e.g. Codex's AGENTS.md policy block). They
    join the hygiene and integrity baseline, so an arm is never scored down
    for its own delivery; edits the session makes to them still count."""
    pack_files = packlib.workspace_files(task)
    baseline_files = dict(pack_files, **(delivered or {}))
    baseline_hashes = {rel: packlib.sha256_bytes(t.encode("utf-8"))
                       for rel, t in baseline_files.items()}
    after = packlib.snapshot(workspace)
    gates = {}

    hidden = []
    for test in task["hidden_tests"]:
        if test["kind"] == "python":
            ok, detail = run_python_test(test, workspace, timeout)
            if not ok:
                hidden.append("hidden_test_failed:%s%s" % (test["name"],
                                                           (" (%s)" % detail) if detail else ""))
    if any(t["kind"] == "python" for t in task["hidden_tests"]):
        gates["hidden_tests"] = hidden

    specs = [t for t in task["hidden_tests"] if t["kind"] == "returned_message"]
    if specs:
        text = allowed_text(task, pack_files)
        gates["returned_message"] = [r for s in specs for r in prose.check(message, s, text)]

    gates["fixture_integrity"] = fixture_integrity(task, baseline_hashes, after)
    hyg_reasons, hygiene = diff_hygiene(task, workspace, baseline_files, after)
    gates["diff_hygiene"] = hyg_reasons

    sw = [t for t in task["hidden_tests"] if t["kind"] == "swebench"]
    if sw:
        reasons = []
        for t in sw:
            ok, detail = swebench_gate(t, workspace)
            if not ok:
                reasons.append(detail or "swebench_failed")
        gates["swebench"] = reasons

    out = {"gates": {g: {"pass": not r, "reasons": r} for g, r in gates.items()},
           "reasons": [r for g in GATES if g in gates for r in gates[g]],
           "hygiene": hygiene}
    out["solved"] = not out["reasons"]
    return out


def find_task(pack, task_id):
    for t in pack["tasks"]:
        if t["id"] == task_id:
            return t
    raise KeyError("no task %r in the pack" % task_id)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pack", required=True, help="dev, example or a pack.json path")
    ap.add_argument("--task", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--message-file", help="the returned message (UTF-8 text)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        pack = packlib.load(packlib.resolve(args.pack))
        task = find_task(pack, args.task)
        message = ""
        if args.message_file:
            with open(args.message_file, encoding="utf-8") as f:
                message = f.read()
        result = score_cell(task, os.path.abspath(args.workspace), message)
    except (OSError, ValueError, KeyError) as exc:
        print("score: %s" % exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("%s: %s" % (args.task, "SOLVED" if result["solved"] else "FAIL"))
        for r in result["reasons"]:
            print("  %s" % r)
    return 0 if result["solved"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
