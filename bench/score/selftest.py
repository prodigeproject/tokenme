"""Scorer self-test (P2-3): the instrument checks itself before any run.

  python bench/score/selftest.py --pack dev [--task ID ...] [--json] [--workers N]

For every task of the pack, the workspace is built fresh in a temp dir, a
solution from the pack is applied (files plus its returned message) and the
cell is scored with bench/score/score.py:
  - the reference solution must be solved;
  - every bad solution must fail.
The pack is also validated against bench/tasks/schema.json first.

bench/runner.py runs this before a live (`--agent real`) run and refuses
(exit 2) unless it passes on 100% of tasks.

Exit codes: 0 all pass, 1 a reference fails or a bad solution passes or the
pack is invalid, 2 usage error. Dev tooling (3.10+). No network.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
for _p in (HERE, os.path.join(BENCH, "tasks"), BENCH):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import packlib  # noqa: E402
import score as scoring  # noqa: E402


def check_solution(task, solution, expect_solved):
    tmp = tempfile.mkdtemp(prefix="tm-selftest-")
    try:
        ws = os.path.join(tmp, "ws")
        packlib.materialize(task, ws)
        packlib.apply_solution(ws, solution)
        result = scoring.score_cell(task, ws, solution.get("message", ""))
    except Exception as exc:  # a broken task is a failed self-test, not a crash
        result = {"solved": None, "reasons": ["error:%s: %s" % (type(exc).__name__, exc)]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = result["solved"] is expect_solved
    return {"task": task["id"], "solution": solution.get("id", "reference"),
            "expect": "solved" if expect_solved else "fail",
            "got": {True: "solved", False: "fail"}.get(result["solved"], "error"),
            "ok": ok, "reasons": result["reasons"]}


def run_pack(pack, task_ids=None, workers=None):
    """{"valid": [...errors], "results": [...], "ok": bool}."""
    errors = packlib.validate(pack)
    if errors:
        return {"valid": errors, "results": [], "ok": False}
    jobs = []
    for task in pack["tasks"]:
        if task_ids and task["id"] not in task_ids:
            continue
        jobs.append((task, task["reference_solution"], True))
        jobs.extend((task, bad, False) for bad in task["bad_solutions"])
    workers = workers or min(8, (os.cpu_count() or 2))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda j: check_solution(*j), jobs))
    return {"valid": [], "results": results, "ok": bool(results) and all(r["ok"] for r in results)}


def summary(report):
    if report["valid"]:
        return ["INVALID PACK: %s" % e for e in report["valid"][:20]]
    lines = []
    for r in report["results"]:
        if not r["ok"]:
            lines.append("FAIL %s/%s: expected %s, got %s %s" % (
                r["task"], r["solution"], r["expect"], r["got"], "; ".join(r["reasons"][:4])))
    tasks = sorted({r["task"] for r in report["results"]})
    bad_tasks = sorted({r["task"] for r in report["results"] if not r["ok"]})
    lines.append("selftest: %d/%d task(s) pass (%d solution checks)" % (
        len(tasks) - len(bad_tasks), len(tasks), len(report["results"])))
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pack", required=True, help="dev, example or a pack.json path")
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--workers", type=int)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        pack = packlib.load(packlib.resolve(args.pack))
    except (OSError, ValueError) as exc:
        print("selftest: %s" % exc, file=sys.stderr)
        return 2
    report = run_pack(pack, set(args.task) or None, args.workers)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print("\n".join(summary(report)))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
