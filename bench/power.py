"""Power, MDE and instrument-validity simulations for the benchmark (P2-5).

Model (the one the plan's reference table was built with):
  cost   log(cost[task, arm, repeat]) = task effect + log(ratio[arm])
         + e, e ~ Normal(0, log_sd); log_sd 0.232 is the audit's per-cell
         log SD. Task effects cancel in the paired difference.
  solve  p[task] ~ Beta(mean_solve * c, (1 - mean_solve) * c), shared by the
         arms under the null; each cell solves with probability p (+ the
         arm's true difference). Lower c = more extreme per-task rates.

Functions:
  cost_mde(n, k, log_sd, alpha, power)    analytic MDE of the geometric-mean
                                          cost ratio (two-sided test, 1 - exp)
  ni_power(n, k, concentration, ...)      simulated power of the quality
                                          non-inferiority rule
  reference_table()                       the table tests/bench/test_power.py
                                          pins (plan section 7)
  aa_false_invalidation(...)              A/A rule (99% CI contains 1.00) vs
                                          a +-3% point window, under the null
  ci_coverage(...)                        95% CI coverage of a true ratio
  holm_null_rate(...)                     family-wise rejection rate of a
                                          3-arm Holm family under the null
  choose_design(pilot, budget)            the sizing rule of P2-0: smallest
                                          k in {3,4,5} (then n in {48,60})
                                          with cost MDE <= 9% after Holm and
                                          NI power >= 80%, inside the budget

The NI simulation uses the normal-approximation lower bound
mean - z(0.95) * sd / sqrt(n) of the per-task solve-fraction differences, a
fast stand-in for analyze.py's cluster-bootstrap bound; the two agree within
the simulation error at n=48 (checked in tests/bench/test_power.py).

Usage:
  python bench/power.py table
  python bench/power.py size --pilot pilot.json [--budget-usd 800]
  python bench/power.py validate        # coverage, Holm null, A/A rule
  python bench/power.py --from-pilot pilot.json [--charter C] [--out F] [--sims N]
      P2-7: per host the smallest k in {3,4,5} (then n in {48,60}) meeting both
      targets; the budget projection (planned cells x pilot mean cost x 1.3)
      against the charter caps, with the cut-order entries applied to fit.
      Seeded: the same pilot.json gives byte-identical output.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import stats  # noqa: E402

LOG_SD = 0.232
MEAN_SOLVE = 0.8
NI_MARGIN = 0.075
MDE_TARGET = 0.09
NI_POWER_TARGET = 0.80


def cost_mde(n, k, log_sd=LOG_SD, alpha=0.05, power=0.8):
    """Smallest true cost reduction detectable with *power* (fraction, e.g. 0.074)."""
    sd_d = math.sqrt(2.0 / k) * log_sd
    z = stats.z_quantile(1 - alpha / 2) + stats.z_quantile(power)
    return 1.0 - math.exp(-z * sd_d / math.sqrt(n))


def ni_power(n, k, concentration, mean_solve=MEAN_SOLVE, margin=NI_MARGIN,
             true_diff=0.0, alpha=0.05, sims=4000, seed=20261107, method="normal",
             B=400):
    """Share of simulated runs where the NI lower bound exceeds -margin."""
    rng = random.Random(seed)
    a, b = mean_solve * concentration, (1 - mean_solve) * concentration
    z = stats.z_quantile(1 - alpha)
    idx = stats.bootstrap_indices(n, B, seed + 1) if method == "bootstrap" else None
    hits = 0
    for _ in range(sims):
        d = []
        for _ in range(n):
            p = rng.betavariate(a, b)
            q = min(1.0, max(0.0, p + true_diff))
            x = sum(1 for _ in range(k) if rng.random() < q)
            y = sum(1 for _ in range(k) if rng.random() < p)
            d.append((x - y) / float(k))
        if method == "bootstrap":
            lb = stats.mean_bootstrap(d, level=1 - alpha, sides="lower", indices=idx)["lo"]
        else:
            lb = sum(d) / n - z * statistics.pstdev(d) / math.sqrt(n)
        hits += lb > -margin
    return hits / float(sims)


def reference_table(sims=4000, seed=20261107):
    """The plan's reference values: NI power and cost MDE at n=48."""
    out = {"ni_power": {}, "cost_mde": {}}
    for k in (3, 5):
        for c in (4, 1):
            out["ni_power"]["k%d_c%d" % (k, c)] = ni_power(48, k, c, sims=sims, seed=seed)
    out["cost_mde"]["n48_k3_a0.05"] = cost_mde(48, 3, alpha=0.05)
    out["cost_mde"]["n48_k3_a0.0167"] = cost_mde(48, 3, alpha=0.05 / 3)
    return out


# --------------------------------------------------------------------------
# Simulated datasets
# --------------------------------------------------------------------------

def simulate_costs(rng, n, k, ratios, log_sd=LOG_SD, task_sd=0.8, base_usd=0.05):
    """{arm: [[cost per repeat] per task]}; ratios maps arm -> true ratio vs 1."""
    out = {arm: [] for arm in ratios}
    for _ in range(n):
        mu = math.log(base_usd) + rng.gauss(0.0, task_sd)
        for arm, r in ratios.items():
            out[arm].append([math.exp(mu + math.log(r) + rng.gauss(0.0, log_sd))
                             for _ in range(k)])
    return out


def per_task_log_diffs(treat, base):
    """mean over repeats of log(cost), treatment minus control, per task."""
    return [sum(math.log(x) for x in t) / len(t) - sum(math.log(x) for x in b) / len(b)
            for t, b in zip(treat, base)]


def aa_false_invalidation(n=48, k=3, log_sd=LOG_SD, sims=5000, B=1000, seed=7,
                          level=0.99, window=0.03):
    """(rate the CI rule invalidates, rate a +-window point rule invalidates)."""
    rng = random.Random(seed)
    idx = stats.bootstrap_indices(n, B, seed + 1)
    ci_bad = win_bad = 0
    for _ in range(sims):
        c = simulate_costs(rng, n, k, {"normal": 1.0, "normal_b": 1.0}, log_sd)
        d = per_task_log_diffs(c["normal_b"], c["normal"])
        r = stats.mean_bootstrap(d, level=level, indices=idx)
        if not (r["lo"] <= 0.0 <= r["hi"]):
            ci_bad += 1
        if abs(math.exp(r["estimate"]) - 1.0) > window:
            win_bad += 1
    return ci_bad / float(sims), win_bad / float(sims)


def ci_coverage(n=48, k=3, log_sd=LOG_SD, ratio=0.92, sims=1000, B=2000, seed=11,
                level=0.95):
    """Share of simulated runs whose CI of the ratio covers the true *ratio*."""
    rng = random.Random(seed)
    idx = stats.bootstrap_indices(n, B, seed + 1)
    target = math.log(ratio)
    hit = 0
    for _ in range(sims):
        c = simulate_costs(rng, n, k, {"normal": 1.0, "arm": ratio}, log_sd)
        r = stats.mean_bootstrap(per_task_log_diffs(c["arm"], c["normal"]),
                                 level=level, indices=idx)
        hit += r["lo"] <= target <= r["hi"]
    return hit / float(sims)


def holm_null_rate(n=48, k=3, log_sd=LOG_SD, arms=3, sims=4000, seed=13, alpha=0.05):
    """Family-wise rejection rate of Holm-adjusted exact Wilcoxon tests at ratio 1."""
    rng = random.Random(seed)
    names = ["c%d" % i for i in range(arms)]
    reject = 0
    for _ in range(sims):
        c = simulate_costs(rng, n, k, dict({"normal": 1.0}, **{a: 1.0 for a in names}),
                           log_sd)
        p = {a: stats.wilcoxon_exact(per_task_log_diffs(c[a], c["normal"]))["p_two_sided"]
             for a in names}
        if any(v < alpha for v in stats.holm(p).values()):
            reject += 1
    return reject / float(sims)


# --------------------------------------------------------------------------
# Sizing rule
# --------------------------------------------------------------------------

def choose_design(pilot, budget_usd=None, arms=None, family_size=3, sims=2000):
    """Apply the P2-0 sizing rule to pilot inputs.

    pilot: {"log_sd", "beta_concentration", "mean_solve", "cost_per_session_usd"}.
    Returns {"chosen": {...} or None, "candidates": [...], "underpowered_ni": bool}.
    """
    log_sd = float(pilot.get("log_sd", LOG_SD))
    conc = float(pilot.get("beta_concentration", 4.0))
    mean_solve = float(pilot.get("mean_solve", MEAN_SOLVE))
    per_session = pilot.get("cost_per_session_usd")
    arms = int(arms or pilot.get("arms", 5))
    cands = []
    for n in (48, 60):
        for k in (3, 4, 5):
            mde = cost_mde(n, k, log_sd, alpha=0.05 / family_size)
            pw = ni_power(n, k, conc, mean_solve=mean_solve, sims=sims)
            cost = None if per_session is None else float(per_session) * n * k * arms
            cands.append({"n": n, "k": k, "cost_mde_holm": round(mde, 4),
                          "ni_power": round(pw, 3), "planned_cost_usd": cost,
                          "fits_budget": (budget_usd is None or cost is None
                                          or cost <= budget_usd)})
    ok = [c for c in cands if c["cost_mde_holm"] <= MDE_TARGET
          and c["ni_power"] >= NI_POWER_TARGET and c["fits_budget"]]
    # smallest k first, then n
    ok.sort(key=lambda c: (c["k"], c["n"]))
    chosen = ok[0] if ok else None
    return {"chosen": chosen, "candidates": cands, "underpowered_ni": chosen is None}


# --------------------------------------------------------------------------
# P2-7: lock n, k and the budget from the A/A pilot
# --------------------------------------------------------------------------

BUDGET_FACTOR = 1.3
# Arms per host in the confirmatory plan (plan section 6): the decision family
# runs on all n tasks; descriptive arms on a seeded 24-task subset at k=3.
DEFAULT_PLAN = {
    "claude-code": {"decision_arms": ["cc_normal", "cc_normal_b", "cc_neutral",
                                      "cc_c1", "cc_c2", "cc_c3"],
                    "holm_family": 3,
                    "descriptive": [{"arm": "ponytail", "mechanism": "policy"},
                                    {"arm": "rtk", "mechanism": "compression"}]},
    "codex": {"decision_arms": ["cx_normal", "cx_normal_b", "cx_neutral", "cx_policy"],
              "holm_family": 1,
              "descriptive": [{"arm": "tm_hint_v01", "mechanism": "route_hint"}]},
}
DESCRIPTIVE_TASKS = 24
DESCRIPTIVE_K = 3
SMOKE_TASKS = 10


def _cells(plan, sizes, smoke_k):
    """Planned cells per host: decision n*k*arms + descriptive 24*3*arms + smoke."""
    out = {}
    for host, p in plan.items():
        if host not in sizes:
            continue
        n, k = sizes[host]
        arms = len(p["decision_arms"])
        out[host] = (n * k * arms + DESCRIPTIVE_TASKS * DESCRIPTIVE_K * len(p["descriptive"])
                     + SMOKE_TASKS * smoke_k * (arms + len(p["descriptive"])))
    return out


def project_budget(pilot_hosts, plan, sizes, charter, smoke_k=3):
    """Planned cells x pilot mean cost x 1.3 per host, against the charter caps.

    Applies the charter's cut order (entries 1-4, modelled below) one at a
    time until the projection fits; entry 5 means: stop, no confirmatory claim.
    """
    budget = (charter or {}).get("budget") or {}
    total_cap = budget.get("budget_usd_cap")
    host_caps = budget.get("per_host_caps_usd") or {}
    plan = json.loads(json.dumps(plan))
    sizes = dict(sizes)
    applied = []

    def projection():
        cells = _cells(plan, sizes, smoke_k)
        per = {h: c * float(pilot_hosts[h]["cost_per_session_usd"]) * BUDGET_FACTOR
               for h, c in cells.items()}
        over = [h for h, v in per.items() if host_caps.get(h) is not None
                and v > float(host_caps[h])]
        tot = sum(per.values())
        fits = not over and (total_cap is None or tot <= float(total_cap))
        return {"cells": cells, "usd": {h: round(v, 2) for h, v in per.items()},
                "total_usd": round(tot, 2), "over_host_caps": over, "fits": fits}

    cuts = list((charter or {}).get("cut_order") or [])
    proj = projection()
    for i, cut in enumerate(cuts, start=1):
        if proj["fits"]:
            break
        if i == 1:
            smoke_k = 1
        elif i == 2:
            for p in plan.values():
                seen, keep = set(), []
                for d in p["descriptive"]:
                    if d["mechanism"] not in seen:
                        keep.append(d)
                        seen.add(d["mechanism"])
                p["descriptive"] = keep
        elif i == 3:
            if len(sizes) > 1:
                keep = "claude-code" if "claude-code" in sizes else sorted(sizes)[0]
                sizes = {keep: sizes[keep]}
        elif i == 4:
            sizes = {h: (n, min(k, 3)) for h, (n, k) in sizes.items()}
        else:
            applied.append(cut)
            proj = dict(proj, stop=True)
            break
        applied.append(cut)
        proj = projection()
    proj["cuts_applied"] = applied
    proj["sizes"] = {h: {"n": n, "k": k} for h, (n, k) in sorted(sizes.items())}
    proj["smoke_k"] = smoke_k
    proj["caps"] = {"total_usd": total_cap, "per_host_usd": host_caps,
                    "illustrative": bool(budget.get("illustrative"))}
    return proj


def from_pilot(pilot, charter=None, sims=2000, plan=None):
    """The deterministic P2-7 sizing document for a pilot.json (see pilot.py)."""
    plan = plan or pilot.get("plan") or DEFAULT_PLAN
    hosts = {h: v for h, v in sorted(pilot.get("hosts", {}).items()) if h in plan}
    per_host, sizes = {}, {}
    for h, v in hosts.items():
        conc = v.get("beta_concentration")
        if conc is None:
            # pilot found no excess variance over binomial: near-homogeneous
            # tasks (the least NI power); 1000 stands in for c -> infinity
            conc = 1000.0 if str(v.get("beta_note", "")).startswith("homogeneous") else 4.0
        inputs = {"log_sd": v.get("log_sd") or LOG_SD,
                  "beta_concentration": conc,
                  "mean_solve": v.get("mean_solve") or MEAN_SOLVE,
                  "cost_per_session_usd": v.get("cost_per_session_usd")}
        res = choose_design(inputs, None, len(plan[h]["decision_arms"]),
                            plan[h]["holm_family"], sims=sims)
        pick = res["chosen"]
        if pick is None:      # underpowered: report the best achievable at the largest size
            best = max(res["candidates"], key=lambda c: (c["ni_power"], -c["cost_mde_holm"]))
            pick = dict(best, underpowered=True)
        per_host[h] = {"inputs": inputs, "chosen": pick, "candidates": res["candidates"],
                       "underpowered_ni": res["underpowered_ni"],
                       "mock_inputs": v.get("agent") == "mock"}
        sizes[h] = (pick["n"], pick["k"])
    budget = project_budget(hosts, plan, sizes, charter) if hosts else None
    under = sorted(h for h, v in per_host.items() if v["underpowered_ni"])
    return {"schema": "tokenme-sizing/1", "sims": sims, "seed": 20261107,
            "targets": {"cost_mde_holm_max": MDE_TARGET, "ni_power_min": NI_POWER_TARGET,
                        "ni_margin_pp": 100 * NI_MARGIN, "budget_factor": BUDGET_FACTOR},
            "pilot_valid": pilot.get("valid"), "pilot_mock": bool(pilot.get("mock")),
            "hosts": per_host, "budget": budget,
            "prereg_statement": (
                "NI is underpowered on %s (achieved power below %.0f%%): an underpowered "
                "non-inferiority result cannot enable any default; those features stay "
                "opt-in." % (", ".join(under), 100 * NI_POWER_TARGET)) if under else
            "NI power >= 80% at the 7.5 pp margin on every host."}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from-pilot", metavar="PILOT_JSON",
                    help="P2-7: lock n, k and the budget from bench/pilot/pilot.py measure")
    ap.add_argument("--charter", help="charter JSON (default bench/charter.json)")
    ap.add_argument("--out", help="write the sizing JSON here (default stdout)")
    ap.add_argument("--sims", type=int, default=2000)
    sub = ap.add_subparsers(dest="cmd")
    t = sub.add_parser("table")
    t.add_argument("--sims", type=int, default=4000)
    s = sub.add_parser("size")
    s.add_argument("--pilot", required=True)
    s.add_argument("--budget-usd", type=float)
    s.add_argument("--arms", type=int)
    sub.add_parser("validate")
    args = ap.parse_args(argv)
    if args.from_pilot:
        with open(args.from_pilot, encoding="utf-8") as f:
            pilot = json.load(f)
        charter_path = args.charter or os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "bench", "charter.json")
        charter = None
        if os.path.isfile(charter_path):
            with open(charter_path, encoding="utf-8") as f:
                charter = json.load(f)
        text = json.dumps(from_pilot(pilot, charter, args.sims), indent=2,
                          sort_keys=True) + "\n"
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
        return 0
    if args.cmd == "table":
        out = reference_table(sims=args.sims)
    elif args.cmd == "size":
        with open(args.pilot, encoding="utf-8") as f:
            pilot = json.load(f)
        out = choose_design(pilot, args.budget_usd, args.arms)
    elif args.cmd == "validate":
        ci, win = aa_false_invalidation()
        out = {"aa_ci_rule_false_invalidation": ci, "aa_window_3pct_false_invalidation": win,
               "coverage_95": ci_coverage(), "holm_null_fwer_3_arms": holm_null_rate()}
    else:
        ap.print_help()
        return 2
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
