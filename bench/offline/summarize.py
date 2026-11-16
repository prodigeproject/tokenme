"""Summaries and the pre-declared P3-4 gate over a score.py result (port of
bench/_cleanroom/h2h/summarize.py).

Per arm, on the host-reachable subset and on all items (prose excluded):
fact recall, lossy items, token-weighted saving and fact-safe saving
(tokens saved only on items whose facts all survived, over all raw
tokens), net-negative items, the per-kind median saving for every kind with
at least 3 items, and the totals without the largest item.

The gate (computed on the reachable subset only; k = 1 because the tool is
deterministic, checked over 3 runs by score.py):
  (a) 100% fact recall and 0 lossy items, and the rule-of-three 95% upper
      bound 3/n on the per-item loss rate at most 7.5%;
  (b) 0 net-negative items;
  (c) fact-safe saving >= 15%, item-bootstrap 95% lower bound >= 8%
      (10,000 resamples, prereg seed), and >= 10% without the largest item;
  (d) per-item fact-safe saving beats the best length-matched naive control
      (one-sided exact Wilcoxon signed-rank test, p < 0.05).
It is 'not_evaluable' (never 'pass') unless the corpus meets the
confirmatory coverage (corpus.coverage), its seal verifies, counts are
o200k and the TokenMe arm was byte-identical over the 3 runs.

  python bench/offline/summarize.py results/heldout.json [--md OUT] [--write-flag]

--write-flag writes tokenme/data/offline_gate.json (the runtime build flag
the P3-5 hook reads); passed is true only for a 'pass' verdict.

Dev tooling (Python 3.10+).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import random
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.append(HERE)

import corpus  # noqa: E402
import stats  # noqa: E402  (bench/stats.py)

GATE_FLAG = os.path.join(corpus.ROOT, "tokenme", "data", "offline_gate.json")
NAIVE = ("tail-20", "head-60")
CONTROLS = ("lm-head", "lm-tail", "lm-headtail")
B = 10000
MIN_SAVING, MIN_LOWER, MIN_EXCL_LARGEST, MAX_RULE3 = 0.15, 0.08, 0.10, 0.075


def _pct(num, den):
    return round(100.0 * num / den, 2) if den else None


def arm_summary(rows):
    raw = sum(r["raw_tok"] for r in rows)
    out = sum(r["out_tok"] for r in rows)
    safe = sum(r["fact_safe_saved"] for r in rows)
    facts = sum(r["facts"] for r in rows)
    kept = sum(r["facts_kept"] for r in rows)
    kinds = {}
    for r in rows:
        kinds.setdefault(r["kind"], []).append(r["saved_pct"])
    largest = max(rows, key=lambda r: r["raw_tok"]) if rows else None
    rest = [r for r in rows if r is not largest]
    rest_raw = sum(r["raw_tok"] for r in rest)
    return {
        "items": len(rows), "raw": raw, "out": out, "saved_pct": _pct(raw - out, raw),
        "fact_recall_pct": _pct(kept, facts), "lossy_items": sum(r["lossy"] for r in rows),
        "fact_safe_saved_pct": _pct(safe, raw),
        "net_negative_items": sum(r["net_negative"] for r in rows),
        "median_item_saved_pct": round(statistics.median(r["saved_pct"] for r in rows), 2)
        if rows else None,
        "per_kind_median_pct": {k: round(statistics.median(v), 2)
                                for k, v in sorted(kinds.items()) if len(v) >= 3},
        "excl_largest": {"largest_id": largest["id"] if largest else None,
                         "saved_pct": _pct(rest_raw - sum(r["out_tok"] for r in rest), rest_raw),
                         "fact_safe_saved_pct": _pct(sum(r["fact_safe_saved"] for r in rest),
                                                     rest_raw)},
    }


def bootstrap_lower(rows, seed, b=B, level=0.95):
    """Item-bootstrap lower bound (one-sided 95%) of the token-weighted
    fact-safe saving: resample items, ratio of sums."""
    n = len(rows)
    if not n:
        return None
    rng = random.Random(seed)
    est = []
    for _ in range(b):
        idx = [rng.randrange(n) for _ in range(n)]
        raw = sum(rows[i]["raw_tok"] for i in idx)
        est.append(sum(rows[i]["fact_safe_saved"] for i in idx) / raw if raw else 0.0)
    est.sort()
    return est[int(b * (1 - level))]


def summarize(result):
    rows = [r for r in result["rows"] if r["kind"] != "prose"]
    arms = list(dict.fromkeys(r["arm"] for r in rows))
    out = {"corpus": result.get("corpus"), "status": result.get("status"), "arms": {}}
    for scope in ("reachable", "all"):
        sel = [r for r in rows if r["reachable"]] if scope == "reachable" else rows
        out["arms"][scope] = {a: arm_summary([r for r in sel if r["arm"] == a]) for a in arms}
    out["gate"] = gate(result, rows)
    return out


def gate(result, rows):
    """The pre-declared verdict: 'pass', 'fail' or 'not_evaluable'."""
    reach = [r for r in rows if r["reachable"]]
    tm = sorted((r for r in reach if r["arm"] == "tokenme"), key=lambda r: r["id"])
    n = len(tm)
    why_not = []
    cov = result.get("coverage") or {}
    if not cov.get("ok"):
        failed = [k for k, v in (cov.get("checks") or {}).items() if not v]
        why_not.append("corpus is not a confirmatory batch (%s)" % ", ".join(failed))
    if result.get("seal_problems"):
        why_not.append("seal: %s" % "; ".join(result["seal_problems"][:3]))
    if any(not m.startswith("tiktoken") for m in result.get("token_method", [])):
        why_not.append("token counts are not o200k (%s)" % ", ".join(result["token_method"]))
    if not (result.get("determinism") or {}).get("identical", False):
        why_not.append("TokenMe arm not byte-identical over 3 runs")
    if n == 0:
        return {"verdict": "not_evaluable", "n": 0, "why_not_evaluable": why_not + ["no items"]}
    raw = sum(r["raw_tok"] for r in tm)
    safe = sum(r["fact_safe_saved"] for r in tm)
    largest = max(tm, key=lambda r: r["raw_tok"])
    rest = [r for r in tm if r is not largest]
    rest_raw = sum(r["raw_tok"] for r in rest)
    lower = bootstrap_lower(tm, result.get("prereg_seed", corpus.PREREG_SEED))
    lossy = sum(r["lossy"] for r in tm)
    cond = {
        "a_recall_100_and_0_lossy": lossy == 0 and all(r["facts_kept"] == r["facts"] for r in tm),
        "a_rule_of_three_bound": 3.0 / n <= MAX_RULE3,
        "b_0_net_negative": not any(r["net_negative"] for r in tm),
        "c_saving_ge_15pct": raw > 0 and safe / raw >= MIN_SAVING,
        "c_bootstrap_lower_ge_8pct": lower is not None and lower >= MIN_LOWER,
        "c_excl_largest_ge_10pct": rest_raw > 0 and sum(
            r["fact_safe_saved"] for r in rest) / rest_raw >= MIN_EXCL_LARGEST,
    }
    # (d) the best length-matched control by total fact-safe saving
    best, best_safe = None, None
    for c in CONTROLS:
        cr = [r for r in reach if r["arm"] == c]
        if len(cr) != n:
            continue
        s = sum(r["fact_safe_saved"] for r in cr)
        if best_safe is None or s > best_safe:
            best, best_safe = c, s
    wil = None
    if best:
        ctrl = {r["id"]: r for r in reach if r["arm"] == best}
        diffs = [(r["fact_safe_saved"] - ctrl[r["id"]]["fact_safe_saved"]) / r["raw_tok"]
                 if r["raw_tok"] else 0.0 for r in tm]
        wil = stats.wilcoxon_exact(diffs)
        cond["d_beats_best_control_p_lt_0_05"] = wil["p_greater"] < 0.05
    else:
        cond["d_beats_best_control_p_lt_0_05"] = False
    detail = {"n": n, "fact_safe_saved_pct": _pct(safe, raw),
              "bootstrap_lower_pct": round(100 * lower, 2) if lower is not None else None,
              "bootstrap": {"B": B, "seed": result.get("prereg_seed", corpus.PREREG_SEED),
                            "one_sided_level": 0.95},
              "excl_largest_pct": _pct(sum(r["fact_safe_saved"] for r in rest), rest_raw),
              "largest_id": largest["id"], "rule_of_three_upper_pct": round(300.0 / n, 2),
              "best_control": best,
              "wilcoxon": None if wil is None else {"n": wil["n"], "p_greater": wil["p_greater"],
                                                    "w_plus": wil["w_plus"]},
              "conditions": cond}
    if why_not:
        verdict = "not_evaluable"
    else:
        verdict = "pass" if all(cond.values()) else "fail"
    detail["verdict"] = verdict
    detail["why_not_evaluable"] = why_not
    return detail


def to_markdown(summary):
    L = ["# Offline held-out gate (P3-4): %s" % summary.get("corpus"), "",
         "Status: %s" % summary.get("status"), ""]
    g = summary["gate"]
    L += ["## Gate (host-reachable subset)", "",
          "Verdict: **%s** (n = %d)." % (g["verdict"], g["n"]), ""]
    for w in g.get("why_not_evaluable", []):
        L.append("- not evaluable: %s" % w)
    if g.get("conditions"):
        L.append("")
        for k, v in g["conditions"].items():
            L.append("- %s: %s" % (k, "met" if v else "NOT met"))
        L += ["", "Fact-safe saving %s%% (bootstrap lower %s%%, without %s %s%%); best "
              "length-matched control %s." % (g["fact_safe_saved_pct"], g["bootstrap_lower_pct"],
                                               g["largest_id"], g["excl_largest_pct"],
                                               g["best_control"])]
    for scope in ("reachable", "all"):
        L += ["", "## Arms: %s items" % scope, "",
              "| arm | items | saved | recall | lossy | fact-safe saved | net-neg | "
              "median item | fact-safe w/o largest |", "|---|---|---|---|---|---|---|---|---|"]
        for a, s in summary["arms"][scope].items():
            L.append("| %s | %d | %s%% | %s%% | %d | %s%% | %d | %s%% | %s%% |" % (
                a, s["items"], s["saved_pct"], s["fact_recall_pct"], s["lossy_items"],
                s["fact_safe_saved_pct"], s["net_negative_items"], s["median_item_saved_pct"],
                s["excl_largest"]["fact_safe_saved_pct"]))
        kinds = {k for s in summary["arms"][scope].values() for k in s["per_kind_median_pct"]}
        if kinds:
            L += ["", "Per-kind median saving (kinds with at least 3 items):", ""]
            for a, s in summary["arms"][scope].items():
                L.append("- %s: %s" % (a, ", ".join("%s %s%%" % kv
                                                     for kv in s["per_kind_median_pct"].items())))
    return "\n".join(L) + "\n"


def commit_order(repo=corpus.ROOT):
    """facts_commit_order() for the held-out corpus in this repository."""
    return corpus.facts_commit_order(
        repo, [os.path.relpath(os.path.join(corpus.HELDOUT_DIR, "manifest.json"), repo),
               os.path.relpath(corpus.HELDOUT_SEAL, repo)],
        [os.path.relpath(corpus.RESULTS_DIR, repo)])


def write_flag(summary, result, path=GATE_FLAG, order=None):
    """Write the runtime build flag. A 'pass' verdict only opens it when git
    shows the facts were committed strictly before any scoring output: a
    corpus written after the compressor was tuned cannot unlock the hook."""
    g = summary["gate"]
    order = commit_order() if order is None else order
    passed = g["verdict"] == "pass" and order["status"] == "ok"
    if passed:
        reason = "passed on the host-reachable subset (n=%d)" % g["n"]
    elif g["verdict"] == "pass":
        reason = "pass refused: facts commit order is %s (%s before %s)" % (
            order["status"], order.get("facts_commit"), order.get("first_scoring_commit"))
    else:
        reason = "%s: %s" % (g["verdict"], "; ".join(g.get("why_not_evaluable") or [
            k for k, v in (g.get("conditions") or {}).items() if not v]))
    flag = {"gate": "P3-4 offline held-out gate (bench/offline/summarize.py --write-flag)",
            "passed": passed,
            "reason": reason,
            "facts_commit_order": order["status"],
            "corpus_sha256": None if result.get("seal_problems") else _seal_digest(),
            "evaluated": _dt.date.today().isoformat()}
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(flag, f, indent=2)
        f.write("\n")
    return flag


def _seal_digest():
    return corpus.sha256_file(corpus.HELDOUT_SEAL) if os.path.isfile(corpus.HELDOUT_SEAL) else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("result")
    ap.add_argument("--md")
    ap.add_argument("--json")
    ap.add_argument("--write-flag", action="store_true")
    args = ap.parse_args(argv)
    path = args.result if os.path.isabs(args.result) else os.path.join(HERE, args.result) \
        if not os.path.isfile(args.result) else args.result
    with open(path, encoding="utf-8") as f:
        result = json.load(f)
    summary = summarize(result)
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump(summary, f, indent=1)
            f.write("\n")
    md = to_markdown(summary)
    if args.md:
        with open(args.md, "w", encoding="utf-8", newline="\n") as f:
            f.write(md)
    print(md)
    if args.write_flag:
        flag = write_flag(summary, result)
        print("build flag: passed=%s (%s)" % (flag["passed"], flag["reason"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
