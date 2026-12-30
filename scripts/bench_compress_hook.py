"""Latency SLO and offline safety check of the P3-5 compression hook.

latency (default): runs `entry.py post-tool-use` as a separate process, the
way Claude Code runs the synchronous hook, on n Bash payloads (default 200)
per run, k runs (default 3), and reports each run's p95 wall time. The SLO
is p95 <= 150 ms on Linux and <= 250 ms on Windows (--gate-ms overrides).
Payload outputs come from the compressor dev corpus
(benchmark/compress_dev/manifest.json; roots other than BENCH need
TOKENME_DEV_<ROOT>) and are topped up with deterministic synthetic test,
cargo and git-log outputs when fewer than n are available; the report says
how many came from each. The shipped build flag says the P3-4 gate has not
passed, so the hook would skip before compressing: the run copies the
tokenme package into a temp dir and sets passed=true in that copy only.

safety (--safety): in-process, no timing. For every dev, held-out
(bench/offline/corpus_heldout) and host-probe output, the hook's decision
(compress() with the '~est' counter plus policy_state.accept) is recounted
in o200k; the check fails when any accepted rewrite is net-negative. It
needs tiktoken with a cached o200k BPE and exits 2 without it.

    python scripts/bench_compress_hook.py [--n 200] [--k 3] [--gate-ms MS] [--json]
    python scripts/bench_compress_hook.py --safety [--json]

Exit 0 pass, 1 fail, 2 setup error. Writes only to temp dirs. Engineering
threshold, no inferential test, no token claim. Dev tooling; never imported
by the tokenme package.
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
for _p in (ROOT, os.path.join(ROOT, "tests", "compress")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tokenme import hostcaps  # noqa: E402

DEV_MANIFEST = os.path.join(ROOT, "benchmark", "compress_dev", "manifest.json")
PROBE_DIR = os.path.join(ROOT, "tests", "fixtures", "host", "claude-code-2.1.123")
SLO_MS = 250.0 if os.name == "nt" else 150.0


def dev_outputs():
    """[(command, stdout)] of the dev fixtures whose root is available."""
    with open(DEV_MANIFEST, encoding="utf-8") as f:
        man = json.load(f)
    roots = {}
    for name, value in man["roots"].items():
        env = os.environ.get("TOKENME_DEV_%s" % name)
        if env:
            roots[name] = env
        elif not value.startswith("${"):
            roots[name] = os.path.join(ROOT, value)
    out = []
    for fx in man["fixtures"]:
        root, _, rel = fx["path"].partition("/")
        path = os.path.join(roots.get(root) or "", rel)
        if roots.get(root) and os.path.isfile(path):
            with open(path, "rb") as f:
                out.append((fx["command"], f.read().decode("utf-8", "surrogateescape")))
    return out


def synthetic_outputs(n):
    from _compsupport import cargo_output, git_log_output, pytest_v_output
    out = []
    i = 0
    while len(out) < n:
        out.append(("pytest -v t%d" % i, pytest_v_output(40 + i % 120, ())))
        out.append(("cargo test --lib t%d" % i, cargo_output(40 + i % 100, ())))
        out.append(("git log -n %d" % (10 + i % 40), git_log_output(10 + i % 40)))
        i += 1
    return out[:n]


def payload(command, stdout, i):
    return json.dumps({"session_id": "bench-p35", "hook_event_name": "PostToolUse",
                       "tool_name": "Bash", "tool_input": {"command": command},
                       "tool_use_id": "t%d" % i,
                       "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False,
                                         "isImage": False}}).encode("utf-8")


def p95(samples):
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]


def gated_copy():
    """A temp copy of the tokenme package whose build flag says passed=true."""
    tmp = tempfile.mkdtemp(prefix="tokenme-p35-latency-")
    shutil.copytree(os.path.join(ROOT, "tokenme"), os.path.join(tmp, "tokenme"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(tmp, "tokenme", "data", "offline_gate.json"), "w",
              encoding="utf-8") as f:
        json.dump({"passed": True, "reason": "latency measurement copy only"}, f)
    return tmp


def latency(n, k, python):
    dev = [o for o in dev_outputs() if len(o[1]) <= hostcaps.INLINE_CAP_CHARS]
    items = (dev + synthetic_outputs(max(0, n - len(dev))))[:n]
    tmp = gated_copy()
    entry = os.path.join(tmp, "tokenme", "hooks", "entry.py")
    home = os.path.join(tmp, "home")
    env = dict(os.environ, TOKENME_HOME=home, TOKENME_NO_LEDGER="1", TOKENME_COMPRESS="bash")
    env.pop("TOKENME_DISABLE", None)
    runs, rewrites = [], 0
    try:
        for r in range(k):
            times = []
            for i, (cmd, out) in enumerate(items):
                data = payload(cmd + " #%d" % r, out, i)
                t0 = time.perf_counter()
                proc = subprocess.run([python, "-S", entry, "post-tool-use",
                                       hostcaps.MIN_HOST_VERSION], input=data,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      env=env, check=False)
                times.append((time.perf_counter() - t0) * 1000.0)
                rewrites += bool(proc.stdout.strip())
            runs.append(round(p95(times), 1))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"n": len(items), "k": k, "dev_items": min(len(dev), n),
            "synthetic_items": len(items) - min(len(dev), n), "p95_ms": runs,
            "worst_p95_ms": max(runs), "rewrites": rewrites, "platform": sys.platform,
            "python": python}


def safety():
    """Accepted rewrites recounted in o200k; None when o200k is unavailable."""
    from tokenme import compress as tc, estimate
    from tokenme.compress import policy_state
    if not estimate.count("probe")[1].startswith("tiktoken"):
        return None
    sys.path.insert(0, os.path.join(ROOT, "bench", "offline"))
    import corpus
    items = [("dev", c, o) for c, o in dev_outputs()]
    man = corpus.load()
    for it in man["items"]:
        if it.get("reachable"):
            items.append(("heldout", it["command"], corpus.item_text(corpus.HELDOUT_DIR, it)))
    for fn in sorted(os.listdir(PROBE_DIR)):
        with open(os.path.join(PROBE_DIR, fn), encoding="utf-8") as f:
            doc = json.load(f)
        resp = doc.get("tool_response")
        if isinstance(resp, dict) and isinstance(resp.get("stdout"), str):
            items.append(("probe", doc["tool_input"]["command"], resp["stdout"]))
    items += [("synthetic", c, o) for c, o in synthetic_outputs(60)]
    home = tempfile.mkdtemp(prefix="tokenme-p35-safety-")
    rows = []
    try:
        for src, cmd, out in items:
            if len(out) > hostcaps.INLINE_CAP_CHARS:
                continue
            res = tc.compress(out, cmd, host_event=hostcaps.SUCCESS_EVENT,
                              host_cap_chars=hostcaps.INLINE_CAP_CHARS,
                              token_counter=policy_state.heuristic_counter, home=home)
            if not res.applied or not policy_state.accept(
                    res.raw_tokens, res.out_tokens, len(out.encode("utf-8", "surrogateescape")),
                    len(res.text.encode("utf-8", "surrogateescape"))):
                continue
            raw_o, out_o = estimate.count(out)[0], estimate.count(res.text)[0]
            rows.append({"source": src, "command": cmd[:60], "o200k_raw": raw_o,
                         "o200k_out": out_o, "net_negative": out_o >= raw_o})
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return {"inputs": len(items), "accepted": len(rows),
            "net_negative": [r for r in rows if r["net_negative"]],
            "by_source": {s: sum(1 for r in rows if r["source"] == s)
                          for s in ("dev", "heldout", "probe", "synthetic")}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--gate-ms", type=float, default=SLO_MS)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--safety", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.safety:
        res = safety()
        if res is None:
            print("bench_compress_hook: --safety needs tiktoken with a cached o200k BPE",
                  file=sys.stderr)
            return 2
        res["pass"] = not res["net_negative"]
    else:
        res = latency(args.n, args.k, args.python)
        res["gate_ms"] = args.gate_ms
        res["pass"] = res["worst_p95_ms"] <= args.gate_ms
    if args.json:
        print(json.dumps(res, indent=2))
    elif args.safety:
        print("accepted rewrites %d of %d inputs %s; net-negative under o200k: %d -> %s"
              % (res["accepted"], res["inputs"], res["by_source"], len(res["net_negative"]),
                 "PASS" if res["pass"] else "FAIL"))
    else:
        print("p95 per run (ms): %s  worst %s  (n=%d: %d dev, %d synthetic; %d rewrites) "
              "gate %s ms -> %s" % (res["p95_ms"], res["worst_p95_ms"], res["n"],
                                    res["dev_items"], res["synthetic_items"], res["rewrites"],
                                    res["gate_ms"], "PASS" if res["pass"] else "FAIL"))
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
