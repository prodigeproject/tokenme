"""P2-8: apply the pre-declared quality-guard decision rule (PREREG_QUALITY.md).

Inputs: the dev corpus (bench/quality/dev/), the committed comparator outputs
(bench/quality/results/comparators.json, written by compare.py) and the
TokenMe guard in this checkout. No tool is run here and nothing is fetched.

Rule (fixed in PREREG_QUALITY.md before the comparator outputs existed):
  A  combined comparator recall on added-weakening dev diffs >= 80%:
     TokenMe builds no added-weakening rules; the docs recommend the tools.
  C  otherwise (all three comparators ran): added-weakening rules may be built.
  keep       the fixed guard's recall on removed-safeguard dev diffs is at
             least the best comparator's + 20 pp: removal detection is rebuilt (P3-8).
  deprecate  otherwise: 'experimental removal lint', investment stops.

With a comparator missing, a part is decided only when the missing tool could
not change it (more tools can only raise combined and best recall); else it is
"pending". The evaluator must first pass its instrument self-test (the frozen
v0.1.0 guard reproduces the audit's TP=10 FN=15 FP=8 TN=9, and the
always/never stubs score 1/1 and 0/0), or the outcome is "invalid".

Usage:
  python bench/quality/decide.py [--json] [--out FILE] [--check]

--check exits 1 unless the outcome line in docs/DECISIONS.md matches.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import evallib  # noqa: E402

COMPARATORS = os.path.join(HERE, "results", "comparators.json")
DECISIONS = os.path.join(evallib.ROOT, "docs", "DECISIONS.md")
TOOLS = ("bandit", "ruff", "semgrep")
A_THRESHOLD = Fraction(4, 5)        # 80 %
KEEP_MARGIN = Fraction(1, 5)        # 20 pp
OUTCOME_RE = re.compile(r"^P2-8 outcome \(decide\.py\): (?P<o>.+?)\s*$", re.M)


def _pct(x: Fraction) -> float:
    return round(float(x) * 100, 1)


def evaluate(corpus: str = evallib.DEV, comparators: str = COMPARATORS) -> dict:
    cases = evallib.load_corpus(corpus)
    problems = evallib.instrument_selftest(cases, corpus)
    with open(comparators, encoding="utf-8") as fh:
        cmp_ = json.load(fh)
    digest = evallib.corpus_digest(corpus)
    if cmp_.get("corpus_sha256") != digest:
        problems.append("comparators.json was produced on a different corpus "
                        "(%s, now %s): rerun compare.py" % (cmp_.get("corpus_sha256"), digest))
    ran = [t for t in TOOLS if cmp_["tools"].get(t, {}).get("status") == "ok"]
    missing = [t for t in TOOLS if t not in ran]

    guard = evallib.guard_flags(evallib.current_guard(), cases, corpus)
    v010 = evallib.guard_flags(evallib.baseline_guard(), cases, corpus)
    tool_flags = {t: {c["id"]: bool(cmp_["cases"].get(c["id"], {}).get(t)) for c in cases}
                  for t in ran}
    combined = {c["id"]: any(tool_flags[t][c["id"]] for t in ran) for c in cases}

    def summary(flags):
        m = evallib.confusion(cases, flags)
        m["recall_removed"] = _pct(evallib.recall_on(cases, flags, "removed-safeguard"))
        m["recall_added"] = _pct(evallib.recall_on(cases, flags, "added-weakening"))
        return m

    comb_added = evallib.recall_on(cases, combined, "added-weakening") if ran else Fraction(0)
    if ran and comb_added >= A_THRESHOLD:
        weakening = "A"
    elif not missing:
        weakening = "C"
    else:
        weakening = "pending"

    g_removed = evallib.recall_on(cases, guard, "removed-safeguard")
    best = max([evallib.recall_on(cases, tool_flags[t], "removed-safeguard") for t in ran],
               default=Fraction(0))
    if g_removed < best + KEEP_MARGIN and ran:
        removal = "deprecate"
    elif not missing:
        removal = "keep"
    else:
        removal = "pending"

    if problems:
        outcome = "invalid"
    else:
        outcome = "weakening=%s; removal=%s" % (weakening, removal)
        if missing:
            outcome += " (not run: %s)" % ", ".join(missing)
    n = {k: sum(1 for c in cases if c["kind"] == k) for k in evallib.KINDS}
    return {
        "schema": 1,
        "outcome": outcome,
        "instrument_problems": problems,
        "corpus": {"sha256": digest, "cases": len(cases), "by_kind": n},
        "comparators_ran": ran,
        "comparators_missing": missing,
        "rule": {"A_threshold_pct": _pct(A_THRESHOLD), "keep_margin_pp": _pct(KEEP_MARGIN)},
        "combined_recall_added_pct": _pct(comb_added),
        "best_comparator_recall_removed_pct": _pct(best),
        "guard_recall_removed_pct": _pct(g_removed),
        "detectors": dict(
            [("tokenme_guard", summary(guard)), ("tokenme_v010", summary(v010))]
            + [(t, summary(tool_flags[t])) for t in ran]
            + ([("comparators_combined", summary(combined))] if ran else [])),
        "per_case": {c["id"]: {"kind": c["kind"], "guard": guard[c["id"]],
                               "v010": v010[c["id"]],
                               **{t: tool_flags[t][c["id"]] for t in ran}} for c in cases},
        "note": "dev corpus, in-sample: the guard fixes were written after reading "
                "these diffs. The sealed held-out corpus (P3-8) judges the result.",
    }


def recorded_outcome(path: str = DECISIONS) -> str | None:
    try:
        with open(path, encoding="utf-8") as fh:
            m = OUTCOME_RE.search(fh.read())
    except OSError:
        return None
    return m.group("o").strip("`* ") if m else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--corpus", default=evallib.DEV)
    ap.add_argument("--comparators", default=COMPARATORS)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="also write the result JSON here")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 unless docs/DECISIONS.md records this outcome")
    args = ap.parse_args(argv)
    res = evaluate(args.corpus, args.comparators)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(res, fh, indent=1, sort_keys=True)
            fh.write("\n")
    if args.json:
        print(json.dumps(res, indent=1, sort_keys=True))
    else:
        print("P2-8 outcome (decide.py): %s" % res["outcome"])
        for p in res["instrument_problems"]:
            print("  instrument: %s" % p)
        for name, m in res["detectors"].items():
            print("  %-22s TP=%-2d FN=%-2d FP=%-2d TN=%-2d removed-recall=%5.1f%% "
                  "added-recall=%5.1f%% FPR=%.2f" % (name, m["tp"], m["fn"], m["fp"], m["tn"],
                                                    m["recall_removed"], m["recall_added"],
                                                    m["fpr"]))
    if args.check:
        rec = recorded_outcome()
        if rec != res["outcome"]:
            print("DECISIONS.md records %r, decide.py gives %r" % (rec, res["outcome"]),
                  file=sys.stderr)
            return 1
    return 0 if res["outcome"] != "invalid" else 1


if __name__ == "__main__":
    sys.exit(main())
