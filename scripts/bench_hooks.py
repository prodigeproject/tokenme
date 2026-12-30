"""Latency benchmark for the record hook path (P0-5, P1-3 latency SLO).

Runs the `tokenme print-hooks --shell bash` PostToolUse command n times per
run, k runs, for each tool type, and reports each run's p95 wall time. The
payloads are the golden P1-3 payloads in tests/fixtures/payloads/ (one per
tool type) plus a 200-line Bash payload; --tools picks a subset. The gate
passes when the worst p95 of every tool type is within the budget (default
150 ms on Windows, 100 ms elsewhere). Engineering threshold, no inferential
test; it makes no token claim. Writes only to a temporary TOKENME_HOME, with
the Stop ledger off (TOKENME_NO_LEDGER=1).

    python scripts/bench_hooks.py [--n 200] [--k 3] [--gate-ms MS]
                                  [--tools bash read ...] [--json]

Exit 0 when the gate passes, 1 when it fails, 2 when bash is missing or a
--tools name is unknown.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tokenme import cli  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "payloads")


def payloads() -> dict:
    """{name: payload bytes}: bash_200_lines plus the golden P1-3 payloads."""
    out = {"bash_200_lines": json.dumps({
        "hook_event_name": "PostToolUse", "session_id": "bench", "tool_name": "Bash",
        "tool_response": {"stdout": "line of output\n" * 200, "stderr": ""}}).encode()}
    for fn in sorted(os.listdir(FIXTURES)):
        if fn.endswith(".json"):
            with open(os.path.join(FIXTURES, fn), encoding="utf-8") as f:
                doc = json.load(f)
            doc.pop("_expect", None)
            doc.pop("_provenance", None)
            doc["session_id"] = "bench"
            out[fn[:-5]] = json.dumps(doc).encode()
    return out


def p95(samples: list) -> float:
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]


def one_run(argv: list, payload: bytes, env: dict, n: int) -> list:
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        subprocess.run(argv, input=payload, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=env, check=False)
        times.append((time.perf_counter() - t0) * 1000.0)
    return times


def main(argv=None) -> int:
    table = payloads()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=200, help="invocations per run")
    ap.add_argument("--k", type=int, default=3, help="runs")
    ap.add_argument("--gate-ms", type=float,
                    default=150.0 if os.name == "nt" else 100.0)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--tools", nargs="+", metavar="NAME",
                    help="payload names (default: all of %s)" % ", ".join(table))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    bash = shutil.which("bash")
    if not bash:
        print("bench_hooks: bash not found", file=sys.stderr)
        return 2
    names = args.tools or list(table)
    unknown = [n for n in names if n not in table]
    if unknown:
        print("bench_hooks: unknown payload(s): " + ", ".join(unknown), file=sys.stderr)
        return 2
    cfg = cli.hook_config("claude-code", "bash", cli.check_interpreter(args.python))
    command = cfg["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    home = tempfile.mkdtemp(prefix="tokenme-bench-")
    env = dict(os.environ, TOKENME_HOME=home, TOKENME_NO_LEDGER="1")
    env.pop("TOKENME_DISABLE", None)
    per_tool = {}
    try:
        for name in names:
            p95s = [p95(one_run([bash, "-c", command], table[name], env, args.n))
                    for _ in range(args.k)]
            per_tool[name] = {"p95_ms": [round(x, 1) for x in p95s],
                              "worst_p95_ms": round(max(p95s), 1),
                              "pass": max(p95s) <= args.gate_ms}
    finally:
        shutil.rmtree(home, ignore_errors=True)
    ok = all(t["pass"] for t in per_tool.values())
    result = {"n": args.n, "k": args.k, "tools": per_tool,
              "worst_p95_ms": max(t["worst_p95_ms"] for t in per_tool.values()),
              "gate_ms": args.gate_ms, "pass": ok, "platform": sys.platform,
              "python": args.python}
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for name, t in per_tool.items():
            print(f"{name:<20} p95 per run (ms): {t['p95_ms']}  worst "
                  f"{t['worst_p95_ms']}  -> {'PASS' if t['pass'] else 'FAIL'}")
        print(f"gate {args.gate_ms} ms -> {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
