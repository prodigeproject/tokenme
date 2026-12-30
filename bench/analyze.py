"""Pre-registered analysis of one benchmark run (P2-5).

  python bench/analyze.py RESULT_ROOT [--out report.json] [--B 10000] [--prereg PREREG]

Input is one result root written by bench/runner.py (its attempts.jsonl
chain is verified first). Output is report.json, which bench/report.py
turns into REPORT.md. The prereg named in the run manifest supplies the
margins and bootstrap B; a repo-relative path resolves against the checkout,
and --prereg names the file explicitly (its sha256 must match the run's).
A published, redacted root (bench/replicate.py, P4-4) is analyzed this way.

Populations. ITT (primary): every planned cell with a terminal attempt; its
cost is the sum over all its attempts and it counts as unsolved unless the
terminal attempt solved. Per-protocol (secondary): cells whose terminal
attempt is ok and not marked un-activated.

Cost endpoint. Per task, the mean of log(cost) over the k repeats; per arm
the paired difference to the reference arm; the effect is the
geometric-mean ratio exp(mean d) with a 95% cluster-bootstrap CI (tasks
resampled; expanded percentile) and an exact Wilcoxon signed-rank p-value.

Families (Holm inside each, never across):
  decision     TokenMe candidates vs normal (per host: one run = one host)
  attribution  candidates vs their length-matched neutral arm
  descriptive  competitors and tm_hint_v01 vs normal; never used for defaults

A/A validity: the 99% CI of normal_b / normal must contain 1.00.
Activation gate (P2-4): per-arm activation over terminal attempts
(bench/arms/activation.rates). A competitor below its threshold (90%) is
'not functional in this setup': it gets no comparison row and is not
ranked. A TokenMe arm below 99% keeps its row, flagged 'below KPI'.
Run status: 'complete' only when every planned cell has a terminal
attempt; otherwise 'incomplete' (or the runner's budget_stop / error).
Quality non-inferiority: the one-sided 95% cluster-bootstrap lower bound of
the per-task solve-fraction difference must exceed -margin (7.5 pp), and
any stratum below -harm (15 pp) raises a harm alarm.
Cost per solved task: sum(cost) / sum(solved), a ratio of sums with a
cluster-bootstrap CI. Descriptive only: paired_test() refuses it.
Realized MDE: from the observed SD of the per-task log differences, at
alpha 0.05 and at the Holm-adjusted alpha of the family.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if os.path.join(HERE, "arms") not in sys.path:
    sys.path.insert(1, os.path.join(HERE, "arms"))

import activation  # noqa: E402
import ledger  # noqa: E402
import stats  # noqa: E402

SCHEMA = 1
USAGE_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
              "fresh_input_tokens", "output_tokens", "requests", "tool_calls")
PAIRED_METRICS = ("log_cost", "solve_fraction")
DESCRIPTIVE_ONLY = ("cost_per_solved",)
DEFAULTS = {"B": 10000, "seed": 20261107, "ni_solve_pp": 7.5, "harm_alarm_pp": 15.0,
            "aa_ci_level": 0.99, "alpha": 0.05}


class AnalysisError(ValueError):
    pass


def paired_test(metric, diffs):
    """Exact Wilcoxon on per-task paired differences of *metric*.

    Cost per solved task is a ratio of sums over cells, not a per-task paired
    quantity, so it is refused here (descriptive CI only).
    """
    if metric in DESCRIPTIVE_ONLY:
        raise AnalysisError("%s is descriptive only (ratio of sums); no Wilcoxon test" % metric)
    if metric not in PAIRED_METRICS:
        raise AnalysisError("unknown paired metric %r" % metric)
    return stats.wilcoxon_exact(diffs)


def _seed(base, *parts):
    h = hashlib.sha256(("%s:" % base + ":".join(parts)).encode()).hexdigest()
    return int(h[:12], 16)


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

def load_root(root):
    """(manifests, attempt records, event records) of a verified result root."""
    try:
        ledger.verify_root(root)
    except ledger.LedgerError as exc:
        raise AnalysisError("ledger broken: %s" % exc)
    manifests = []
    for path in sorted(glob.glob(os.path.join(root, "run-*.json"))):
        with open(path, encoding="utf-8") as f:
            manifests.append(json.load(f))
    if not manifests:
        raise AnalysisError("no run manifest in %s" % root)
    attempts = [r for r in ledger.read_records(os.path.join(root, ledger.ATTEMPTS))
                if r.get("kind") == "attempt"]
    events = ledger.read_records(os.path.join(root, ledger.EVENTS))
    return manifests, attempts, events


def itt_attempts(attempts):
    """The ITT dataset: every attempt, retries included, in ledger order."""
    return sorted(attempts, key=lambda r: r["seq"])


def cell_table(attempts, population="itt"):
    """One row per cell with a terminal attempt (ITT) or a usable one (per-protocol)."""
    by = {}
    for r in itt_attempts(attempts):
        by.setdefault(r["cell_id"], []).append(r)
    rows = []
    for cid, recs in sorted(by.items()):
        recs.sort(key=lambda r: r["attempt"])
        term = [r for r in recs if r.get("terminal")]
        if not term:
            continue
        t = term[-1]
        if population == "pp" and not (t["status"] == "ok" and t.get("activated") is not False):
            continue
        usage = {k: sum(int((r.get("usage") or {}).get(k) or 0) for r in recs)
                 for k in USAGE_KEYS}
        rows.append({"cell_id": cid, "task": t["task"], "arm": t["arm"], "repeat": t["repeat"],
                     "stratum": t.get("stratum", "unstratified"),
                     "cost": sum(float(r.get("cost_usd") or 0) for r in recs),
                     "solved": t.get("solved") is True, "status": t["status"],
                     "attempts": len(recs), "usage": usage})
    return rows


# --------------------------------------------------------------------------
# Per-arm summaries and comparisons
# --------------------------------------------------------------------------

def _by_task(rows, arm):
    out = {}
    for r in rows:
        if r["arm"] == arm:
            out.setdefault(r["task"], []).append(r)
    return out


def arm_totals(rows, arm, B, seed):
    mine = [r for r in rows if r["arm"] == arm]
    tot = {k: sum(r["usage"][k] for r in mine) for k in USAGE_KEYS}
    solved = sum(1 for r in mine if r["solved"])
    cost = sum(r["cost"] for r in mine)
    out = dict(tot, arm=arm, cells=len(mine), cost_usd=round(cost, 6), solved=solved,
               solve_rate=(solved / float(len(mine))) if mine else None,
               retries=sum(r["attempts"] - 1 for r in mine),
               cells_without_cost=sum(1 for r in mine if r["cost"] <= 0))
    out["cost_per_solved"] = cost_per_solved(rows, arm, B, seed)
    return out


def cost_per_solved(rows, arm, B, seed):
    """sum(cost) / sum(solved) with a cluster-bootstrap (tasks) CI. Descriptive."""
    tasks = list(_by_task(rows, arm).values())
    if not tasks:
        return {"value": None, "lo": None, "hi": None, "method": "ratio of sums"}

    def stat(clusters):
        return stats.ratio_of_sums([c["cost"] for cl in clusters for c in cl],
                                   [1 if c["solved"] else 0 for cl in clusters for c in cl])

    def boot_stat(clusters):
        v = stat(clusters)
        return float("inf") if v is None else v      # a resample with no solved cell

    value = stat(tasks)
    res = stats.cluster_bootstrap(tasks, boot_stat, B=B, seed=_seed(seed, arm, "cps"),
                                  expanded=True)
    hi = None if res["hi"] == float("inf") else res["hi"]
    lo = None if res["lo"] == float("inf") else res["lo"]
    return {"value": value, "lo": lo, "hi": hi, "method": "ratio of sums",
            "test": None}


def compare(rows, arm, ref, B, seed, level=0.95, ni_pp=7.5, harm_pp=15.0, alpha=0.05,
            family_size=1):
    """Paired comparison of *arm* against *ref* on per-task means."""
    a, b = _by_task(rows, arm), _by_task(rows, ref)
    tasks = sorted(t for t in a if t in b)
    d, s, strata = [], [], {}
    for t in tasks:
        ca = [c["cost"] for c in a[t] if c["cost"] > 0]
        cb = [c["cost"] for c in b[t] if c["cost"] > 0]
        sa = sum(1 for c in a[t] if c["solved"]) / float(len(a[t]))
        sb = sum(1 for c in b[t] if c["solved"]) / float(len(b[t]))
        s.append(sa - sb)
        st = a[t][0]["stratum"]
        bucket = strata.setdefault(st, {"d": [], "s": []})
        bucket["s"].append(sa - sb)
        if ca and cb:
            dd = sum(math.log(x) for x in ca) / len(ca) - sum(math.log(x) for x in cb) / len(cb)
            d.append(dd)
            bucket["d"].append(dd)
    row = {"arm": arm, "vs": ref, "n_tasks": len(tasks), "n_tasks_cost": len(d)}
    if len(d) >= 2:
        ci = stats.mean_bootstrap(d, B=B, seed=_seed(seed, arm, ref, "cost"), level=level)
        w = paired_test("log_cost", d)
        sd = statistics.stdev(d)
        row.update({
            "ratio": math.exp(ci["estimate"]), "lo": math.exp(ci["lo"]),
            "hi": math.exp(ci["hi"]), "level": level,
            "wilcoxon_p": w["p_two_sided"], "w_plus": w["w_plus"], "w_minus": w["w_minus"],
            "sign_p": stats.sign_test(d)["p_two_sided"], "log_sd_task_diff": sd,
            "mde": mde_from_sd(sd, len(d), alpha), "mde_holm": mde_from_sd(
                sd, len(d), alpha / max(1, family_size)),
        })
    else:
        row.update({"ratio": None, "lo": None, "hi": None, "level": level,
                    "wilcoxon_p": None, "sign_p": None, "mde": None, "mde_holm": None})
    if len(s) >= 2:
        lb = stats.mean_bootstrap(s, B=B, seed=_seed(seed, arm, ref, "solve"), level=0.95,
                                  sides="lower")
        row["ni"] = {"diff_pp": 100 * lb["estimate"], "lb95_pp": 100 * lb["lo"],
                     "margin_pp": ni_pp, "holds": 100 * lb["lo"] > -ni_pp}
    else:
        row["ni"] = {"diff_pp": None, "lb95_pp": None, "margin_pp": ni_pp, "holds": False}
    row["strata"] = {}
    for st, v in sorted(strata.items()):
        sd_ = sum(v["s"]) / len(v["s"]) if v["s"] else None
        row["strata"][st] = {
            "n_tasks": len(v["s"]),
            "ratio": math.exp(sum(v["d"]) / len(v["d"])) if v["d"] else None,
            "solve_diff_pp": None if sd_ is None else 100 * sd_,
            "harm_alarm": sd_ is not None and 100 * sd_ < -harm_pp}
    row["harm_alarm"] = sorted(k for k, v in row["strata"].items() if v["harm_alarm"])
    return row


def mde_from_sd(sd, n, alpha, power=0.8):
    z = stats.z_quantile(1 - alpha / 2) + stats.z_quantile(power)
    return 1.0 - math.exp(-z * sd / math.sqrt(n))


def family(rows, pairs, B, seed, opts):
    """Rows for [(arm, ref)] with Holm-adjusted p-values inside this family only."""
    out = [compare(rows, a, r, B, seed, ni_pp=opts["ni_solve_pp"],
                   harm_pp=opts["harm_alarm_pp"], alpha=opts["alpha"],
                   family_size=len(pairs)) for a, r in pairs]
    ps = {"%s|%s" % (r["arm"], r["vs"]): r["wilcoxon_p"] for r in out
          if r["wilcoxon_p"] is not None}
    adj = stats.holm(ps) if ps else {}
    for r in out:
        r["holm_p"] = adj.get("%s|%s" % (r["arm"], r["vs"]))
    return out


def prereg_path_of(man, prereg=None):
    """The prereg file of run manifest *man*, or None when it has none on disk.

    *prereg* overrides the manifest and must hash to its prereg_sha256; a
    relative manifest path resolves against the cwd, then the checkout."""
    if prereg:
        want, got = man.get("prereg_sha256"), ledger.sha256_text_file(prereg)
        if want and got != want:
            raise AnalysisError("prereg %s has sha256 %s, the run recorded %s"
                                % (prereg, got[:12], str(want)[:12]))
        return prereg
    path = man.get("prereg")
    if not path:
        return None
    if os.path.isfile(path):
        return path
    alt = os.path.join(os.path.dirname(HERE), path)
    if not os.path.isabs(path) and os.path.isfile(alt):
        return alt
    return None


def dumps(report):
    """The report.json text main() writes (the replication kit hashes it)."""
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


def analyze(root, B=None, seed=None, opts=None, prereg=None):
    manifests, attempts, events = load_root(root)
    man = manifests[0]
    o = dict(DEFAULTS)
    prereg_doc = None
    ppath = prereg_path_of(man, prereg)
    if ppath:
        with open(ppath, encoding="utf-8") as f:
            prereg_doc = json.load(f)
        o.update({k: prereg_doc["margins"][k] for k in ("ni_solve_pp", "harm_alarm_pp",
                                                          "aa_ci_level")})
        o["B"] = prereg_doc["design"]["bootstrap_B"]
    o.update(opts or {})
    B = int(B or o["B"])
    seed = seed if seed is not None else man.get("seed", o["seed"])
    arms = man["arms"]
    control = [a["id"] for a in arms if a["family"] == "control"]
    if len(control) != 1:
        raise AnalysisError("need exactly one control arm, found %r" % control)
    ref = control[0]
    runs = sorted({r["run_id"] for r in attempts} | {m["run_id"] for m in manifests})
    planned = sum(len(b["arms"]) for b in man.get("schedule", []))
    status = "complete"
    for e in events:
        if e.get("kind") == "run_end":
            status = e.get("status", status)
    act = activation.rates(attempts, arms)
    not_functional = sorted(a for a, e in act.items() if e.get("kind") == "competitor"
                            and not e.get("rankable", True))
    below_kpi = sorted(a for a, e in act.items() if e.get("status") == "below KPI")
    report = {
        "schema": SCHEMA, "generator": "bench/analyze.py", "run_id": man["run_id"],
        "runs": runs, "mode": man["mode"], "agent": man.get("agent"), "host": man["host"],
        "model": man.get("model"), "prereg_sha256": man.get("prereg_sha256"),
        "prereg_arms": [a["id"] for a in prereg_doc["arms"]] if prereg_doc else None,
        "run_status": status, "k": man.get("k"), "seed": seed, "bootstrap_B": B,
        "options": {k: o[k] for k in ("ni_solve_pp", "harm_alarm_pp", "aa_ci_level", "alpha")},
        "arms": [{"id": a["id"], "family": a["family"], "neutral": a.get("neutral")}
                 for a in arms],
        "cells_planned": planned,
        "attempts": len(attempts),
        "activation": act, "not_functional": not_functional, "below_kpi": below_kpi,
    }
    for pop, key in (("itt", "itt"), ("pp", "per_protocol")):
        rows = cell_table(attempts, pop)
        decision = [(a["id"], ref) for a in arms if a["family"] == "decision"]
        attribution = [(a["id"], a["neutral"]) for a in arms
                       if a["family"] == "decision" and a.get("neutral")]
        descriptive = [(a["id"], ref) for a in arms if a["family"] == "descriptive"
                       and a["id"] not in not_functional]
        aa = [a["id"] for a in arms if a["family"] == "aa"]
        block = {
            "cells": len(rows),
            "totals": [arm_totals(rows, a["id"], B, seed) for a in arms],
            "families": {"decision": family(rows, decision, B, seed, o),
                         "attribution": family(rows, attribution, B, seed, o),
                         "descriptive": family(rows, descriptive, B, seed, o)},
            "aa": [],
        }
        for a in aa:
            r = compare(rows, a, ref, B, seed, level=o["aa_ci_level"],
                        ni_pp=o["ni_solve_pp"], harm_pp=o["harm_alarm_pp"], alpha=o["alpha"])
            r["valid"] = r["lo"] is not None and r["lo"] <= 1.0 <= r["hi"]
            block["aa"].append(r)
        report[key] = block
    itt = report["itt"]
    report["cells_with_terminal_attempt"] = itt["cells"]
    report["terminal_share"] = (itt["cells"] / float(planned)) if planned else None
    if report["run_status"] == "complete" and planned and itt["cells"] < planned:
        report["run_status"] = "incomplete"
    report["aa_valid"] = all(r["valid"] for r in itt["aa"]) if itt["aa"] else None
    mdes = [r["mde_holm"] for r in itt["families"]["decision"] if r.get("mde_holm") is not None]
    report["realized_mde_holm"] = max(mdes) if mdes else None
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("root")
    ap.add_argument("--out")
    ap.add_argument("--B", type=int)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--prereg", help="the run's prereg.json (default: the manifest's path)")
    args = ap.parse_args(argv)
    try:
        report = analyze(args.root, B=args.B, seed=args.seed, prereg=args.prereg)
    except (AnalysisError, OSError) as exc:
        print("analyze: %s" % exc, file=sys.stderr)
        return 2
    out = args.out or os.path.join(args.root, "report.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(report))
    print("WROTE %s (%s, %s, %d cells)" % (out, report["mode"], report["run_status"],
                                          report["itt"]["cells"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
