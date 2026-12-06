"""A/A pilot (P2-7): plan it, measure it, and feed the sizing rule.

  python bench/pilot/pilot.py design --host claude-code --model M --out DIR
      writes DIR/pilot-<host>.design.json and DIR/dev20.json: normal vs
      normal_b on 20 dev-pack tasks (seeded, stratified) x k=3. Run it with
      bench/runner.py --design ... (EXPLORATORY; --agent real is paid).
  python bench/pilot/pilot.py measure ROOT [ROOT...] --out DIR
      reads verified result roots (one per host) and writes DIR/pilot.json
      (the inputs of `bench/power.py --from-pilot`) and DIR/PILOT_AA.md.

Measured per host and model: cost per session (mean, SD), the per-cell log
SD (pooled within-task SD of log cost), the per-task solve heterogeneity as
a Beta concentration (method of moments on per-task solve fractions,
corrected for k binomial draws), the errored-cell rate and wall time. The
validity gate: the 99% cluster-bootstrap CI of normal_b/normal contains
1.00 and at most 10% of cells errored, on every host; otherwise the harness
is fixed and the pilot rerun, and no confirmatory run is scheduled.

No pilot has been run: the only result roots so far are MOCK dry runs, and
measure() labels a mock root as such in everything it writes.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
CODE_ROOT = os.path.dirname(BENCH)
for _p in (BENCH, CODE_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import analyze  # noqa: E402
import ledger  # noqa: E402

DEV_PACK = "bench/tasks/dev/pack.json"
N_TASKS = 20
K = 3
SEED = 20261107
ERROR_RATE_MAX = 0.10
AA_LEVEL = 0.99
FIELDS = ("cost_per_session_usd", "cost_sd_usd", "log_sd", "beta_concentration",
          "mean_solve", "error_rate", "wall_time_s_mean", "wall_time_s_median")


def pick_tasks(pack, n=N_TASKS, seed=SEED):
    """*n* task ids, stratified: round-robin over strata in seeded order."""
    by = {}
    for t in sorted(pack["tasks"], key=lambda t: t["id"]):
        by.setdefault(t.get("stratum", "unstratified"), []).append(t["id"])
    for s, ids in by.items():
        random.Random("%s:%s" % (seed, s)).shuffle(ids)
    order = sorted(by)
    out = []
    while len(out) < n and any(by.values()):
        for s in order:
            if by[s] and len(out) < n:
                out.append(by[s].pop(0))
    return sorted(out)


def subset_pack(pack, ids):
    sub = dict(pack)
    sub["tasks"] = [t for t in pack["tasks"] if t["id"] in set(ids)]
    sub["subsets"] = {}
    sub["description"] = ("A/A pilot subset of %s (%d tasks, seeded stratified pick, "
                          "P2-7). Contaminated dev tasks: exploratory only."
                          % (pack.get("suite"), len(ids)))
    return sub


def write_design(host, model, out_dir, repo=CODE_ROOT, effort="", seed=SEED):
    with open(os.path.join(repo, DEV_PACK), encoding="utf-8") as f:
        pack = json.load(f)
    ids = pick_tasks(pack, seed=seed)
    os.makedirs(out_dir, exist_ok=True)
    pack_path = os.path.join(out_dir, "dev20.json")
    with open(pack_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(subset_pack(pack, ids), f, indent=1, sort_keys=True)
        f.write("\n")
    design = {"run_id": "pilot-aa-%s" % host, "mode": "exploratory",
              "host": {"name": host, "model": model, "effort": effort},
              "pack": os.path.abspath(pack_path), "arms": ["normal", "normal_b"],
              "design": {"k": K, "seed": seed, "workers": 4}}
    path = os.path.join(out_dir, "pilot-%s.design.json" % host)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(design, f, indent=2, sort_keys=True)
        f.write("\n")
    return path, ids


# --------------------------------------------------------------------------
# Measurement
# --------------------------------------------------------------------------

def beta_concentration(fractions, k):
    """Method-of-moments Beta concentration c of per-task solve rates.

    For a beta-binomial with k draws, Var(x/k) = m(1-m)(k+c)/(k(c+1)), so
    with r = Var/(m(1-m)): c = k(1-r)/(rk-1). r*k <= 1 means no detectable
    heterogeneity (returned as None, 'homogeneous'); r >= 1 means c -> 0.
    """
    if len(fractions) < 2:
        return None, "too few tasks"
    m = sum(fractions) / len(fractions)
    if m <= 0 or m >= 1:
        return None, "mean solve rate is %g" % m
    v = statistics.pvariance(fractions)
    r = v / (m * (1 - m))
    if r * k <= 1:
        return None, "homogeneous (no excess variance over binomial)"
    if r >= 1:
        return 0.01, "maximal heterogeneity (clamped at 0.01)"
    return k * (1 - r) / (r * k - 1), "method of moments"


def pooled_log_sd(rows):
    """Pooled within-task SD of log cost over all cells (both A/A arms)."""
    by = {}
    for r in rows:
        if r["cost"] > 0:
            by.setdefault(r["task"], []).append(math.log(r["cost"]))
    ss = df = 0.0
    for vals in by.values():
        if len(vals) > 1:
            mu = sum(vals) / len(vals)
            ss += sum((x - mu) ** 2 for x in vals)
            df += len(vals) - 1
    return math.sqrt(ss / df) if df else None


def measure_root(root, B=10000, seed=12345):
    """Pilot fields of one host's result root."""
    manifests, attempts, _events = analyze.load_root(root)
    man = manifests[0]
    rows = analyze.cell_table(attempts)
    terminal = [r for r in attempts if r.get("terminal")]
    costs = [r["cost"] for r in rows if r["cost"] > 0]
    by_task, per_arm = {}, {}
    for r in rows:
        by_task.setdefault(r["task"], []).append(r["solved"])
        per_arm[(r["task"], r["arm"])] = per_arm.get((r["task"], r["arm"]), 0) + 1
    k = max(per_arm.values()) if per_arm else K
    draws = max(len(v) for v in by_task.values()) if by_task else 2 * K
    # under A/A both arms share the task's solve rate: pool their draws
    fracs = [sum(v) / float(len(v)) for v in by_task.values()]
    conc, conc_note = beta_concentration(fracs, draws)
    walls = [float(r.get("duration_s") or 0) for r in terminal]
    errored = sum(1 for r in rows if r["status"] != "ok")
    aa = analyze.compare(rows, "normal_b", "normal", B, seed, level=AA_LEVEL)
    try:
        counts = ledger.verify_root(root)
        ledger_ok = True
    except ledger.LedgerError:
        counts, ledger_ok = None, False
    out = {
        "host": man["host"], "model": man["model"], "agent": man["agent"],
        "run_id": man["run_id"], "mode": man["mode"],
        "label": "MOCK DRY RUN - not a pilot measurement" if man["agent"] == "mock"
        else "pilot measurement (EXPLORATORY)",
        "cells": len(rows), "tasks": len(by_task), "k": k, "draws_per_task": draws,
        "cost_per_session_usd": sum(costs) / len(costs) if costs else None,
        "cost_sd_usd": statistics.stdev(costs) if len(costs) > 1 else None,
        "log_sd": pooled_log_sd(rows),
        "beta_concentration": conc, "beta_note": conc_note,
        "mean_solve": sum(fracs) / len(fracs) if fracs else None,
        "error_rate": errored / float(len(rows)) if rows else None,
        "wall_time_s_mean": sum(walls) / len(walls) if walls else None,
        "wall_time_s_median": statistics.median(walls) if walls else None,
        "aa": {"ratio": aa.get("ratio"), "lo": aa.get("lo"), "hi": aa.get("hi"),
               "level": AA_LEVEL, "n_tasks": aa.get("n_tasks")},
        "ledger_verified": ledger_ok, "ledger_counts": counts,
    }
    ci_ok = aa.get("lo") is not None and aa["lo"] <= 1.0 <= aa["hi"]
    err_ok = out["error_rate"] is not None and out["error_rate"] <= ERROR_RATE_MAX
    out["valid"] = bool(ci_ok and err_ok and ledger_ok)
    out["validity_reasons"] = [m for ok, m in (
        (ci_ok, "99%% CI of normal_b/normal [%s, %s] must contain 1.00"
         % (aa.get("lo"), aa.get("hi"))),
        (err_ok, "errored cells %s must be <= 10%%" % out["error_rate"]),
        (ledger_ok, "ledger must verify")) if not ok]
    return out


def measure(roots, B=10000, seed=12345):
    hosts = {}
    for root in roots:
        m = measure_root(root, B, seed)
        if m["host"] in hosts:
            raise ValueError("two result roots for host %s" % m["host"])
        hosts[m["host"]] = m
    return {"schema": "tokenme-pilot/1", "hosts": hosts,
            "valid": all(h["valid"] for h in hosts.values()) if hosts else False,
            "mock": any(h["agent"] == "mock" for h in hosts.values())}


def _f(v, fmt="%.4f"):
    return "n/a" if v is None else fmt % v


def render_md(pilot, roots):
    lines = ["# A/A pilot (P2-7)", ""]
    if pilot["mock"]:
        lines += ["**MOCK DRY RUN.** Produced by the mock agent; these numbers are not a "
                  "pilot measurement and must not size any run.", ""]
    lines += ["Result roots: " + ", ".join("`%s`" % r for r in roots), "",
              "Validity gate (every host): the 99%% cluster-bootstrap CI of normal_b/normal "
              "contains 1.00, errored cells <= 10%%, and `bench/ledger.py verify` passes. "
              "Overall: **%s**." % ("valid" if pilot["valid"] else "NOT valid: fix the "
                                   "harness and rerun; no confirmatory run is scheduled"),
              "", "| field | " + " | ".join(sorted(pilot["hosts"])) + " |",
              "|---|" + "---:|" * len(pilot["hosts"])]
    hs = [pilot["hosts"][h] for h in sorted(pilot["hosts"])]
    rows = [("model", lambda h: h["model"]), ("agent", lambda h: h["agent"]),
            ("cells / tasks / k", lambda h: "%d / %d / %d" % (h["cells"], h["tasks"], h["k"])),
            ("cost per session (USD)", lambda h: _f(h["cost_per_session_usd"])),
            ("cost SD (USD)", lambda h: _f(h["cost_sd_usd"])),
            ("per-cell log SD", lambda h: _f(h["log_sd"])),
            ("Beta concentration", lambda h: "%s (%s)" % (_f(h["beta_concentration"], "%.3f"),
                                                          h["beta_note"])),
            ("mean solve rate", lambda h: _f(h["mean_solve"], "%.3f")),
            ("error rate", lambda h: _f(h["error_rate"], "%.3f")),
            ("wall time per cell, mean / median (s)",
             lambda h: "%s / %s" % (_f(h["wall_time_s_mean"], "%.1f"),
                                    _f(h["wall_time_s_median"], "%.1f"))),
            ("A/A ratio [99% CI]", lambda h: "%s [%s, %s]" % (
                _f(h["aa"]["ratio"]), _f(h["aa"]["lo"]), _f(h["aa"]["hi"]))),
            ("ledger verified", lambda h: "yes" if h["ledger_verified"] else "NO"),
            ("valid", lambda h: "yes" if h["valid"] else "no: " + "; ".join(
                h["validity_reasons"]))]
    for name, fn in rows:
        lines.append("| %s | %s |" % (name, " | ".join(str(fn(h)) for h in hs)))
    lines += ["", "Next: `python bench/power.py --from-pilot pilot.json` picks n, k and the "
              "budget (deterministic), and the result goes to docs/DECISIONS.md and the "
              "PREREG draft before pack C is unsealed.", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("design")
    d.add_argument("--host", required=True, choices=("claude-code", "codex"))
    d.add_argument("--model", required=True)
    d.add_argument("--effort", default="")
    d.add_argument("--out", required=True)
    m = sub.add_parser("measure")
    m.add_argument("roots", nargs="+")
    m.add_argument("--out", required=True)
    m.add_argument("--bootstrap-b", type=int, default=10000)
    args = ap.parse_args(argv)
    if args.cmd == "design":
        path, ids = write_design(args.host, args.model, args.out, effort=args.effort)
        print("%s (%d tasks: %s)" % (path, len(ids), ", ".join(ids)))
        return 0
    if args.cmd == "measure":
        try:
            pilot = measure(args.roots, B=args.bootstrap_b)
        except (analyze.AnalysisError, ValueError) as exc:
            print("pilot: %s" % exc, file=sys.stderr)
            return 2
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "pilot.json"), "w", encoding="utf-8",
                  newline="\n") as f:
            json.dump(pilot, f, indent=2, sort_keys=True)
            f.write("\n")
        with open(os.path.join(args.out, "PILOT_AA.md"), "w", encoding="utf-8",
                  newline="\n") as f:
            f.write(render_md(pilot, args.roots))
        print("pilot %s -> %s" % ("valid" if pilot["valid"] else "NOT valid", args.out))
        return 0 if pilot["valid"] else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
