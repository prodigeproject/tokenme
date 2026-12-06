"""P3-8: score the rebuilt quality guard against the pre-declared gate.

Two corpora, one scorer:

  dev      the 42 audited diffs (bench/quality/dev/). In-sample: the rules
           were written after reading them, so these numbers are exploratory.
           Writes results/dev_p3_8.json and RESULTS.md.
  heldout  the sealed corpus by the independent author. Opened exactly once,
           at v0.4.0-rc, by a tagged CI run whose output is committed
           verbatim. Refused while heldout/MANIFEST.sha256 lists no files,
           or when a listed file's hash does not match.

Each case is scanned twice: diff mode (scan_diff on the stored diff, what
`git diff | tokenme quality --diff -` sees) and pair mode (scan_pairs on the
before/after files, which adds the Python AST layer).

Gate (plan item P3-8, declared before the held-out set exists; k=1, the guard
is deterministic):
  - removed-safeguard recall at MEDIUM or above >= 0.80, Wilson 95% lower
    bound >= 0.65;
  - benign FPR (any finding) <= 0.15, Wilson 95% upper bound <= 0.30;
  - 0 benign diffs at HIGH;
  - better than v0.1.0 by an exact McNemar test on paired per-diff
    correctness, p < 0.01;
  - mutation score >= 0.75 on quality*.py (measured by
    tests/mutation/run_mutants.py, not here: reported as not_measured).
A failed threshold ships the measured numbers and keeps the guard labelled
"advisory heuristic". No token claim.

Usage:
  python bench/quality/evaluate.py [--write] [--check] [--heldout]

Dev tooling only: stdlib, no network, never imported by the tokenme package.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import evallib  # noqa: E402

RESULTS_JSON = os.path.join(HERE, "results", "dev_p3_8.json")
RESULTS_MD = os.path.join(HERE, "RESULTS.md")
HELDOUT = os.path.join(HERE, "heldout")
MANIFEST = os.path.join(HELDOUT, "MANIFEST.sha256")
RANK = {"clean": -1, "info": 0, "low": 1, "medium": 2, "high": 3}
Z95 = 1.959963984540054

GATE = {"recall_removed_min": 0.80, "recall_removed_wilson_lo_min": 0.65,
        "fpr_max": 0.15, "fpr_wilson_hi_max": 0.30, "benign_high_max": 0,
        "mcnemar_p_max": 0.01, "mutation_score_min": 0.75}


def wilson(k: int, n: int) -> tuple:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + Z95 ** 2 / n
    c = (p + Z95 ** 2 / (2 * n)) / d
    h = Z95 * math.sqrt(p * (1 - p) / n + Z95 ** 2 / (4 * n * n)) / d
    return (round(max(0.0, c - h), 4), round(min(1.0, c + h), 4))


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p (binomial on the discordant pairs)."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(b, c) + 1)) / 2 ** n
    return round(min(1.0, 2 * tail), 6)


def manifest_entries(path: str = MANIFEST) -> list:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                digest, _, rel = line.partition("  ")
                out.append((digest, rel.strip()))
    return out


def scan_case(guard, case: dict, corpus: str) -> dict:
    d = guard.scan_diff(evallib.read_diff(case, corpus))
    pairs = [(rel,) + tuple(evallib.read_pair(case, rel, corpus)) for rel in case["files"]]
    p = guard.scan_pairs(pairs)

    def brief(r):
        return {"risk": r["risk"], "notes": r.get("notes", []),
                "findings": ["%s:%s %s %s" % (i["file"], i["line"], i["rule_id"], i["severity"])
                             for i in r["items"]]}
    return {"diff": brief(d), "pair": brief(p)}


def score(cases: list, risks: dict, v010: dict) -> dict:
    """risks: {id: risk}; v010: {id: flagged}."""
    def flagged(cid, at):
        return RANK[risks[cid]] >= RANK[at]

    rs = [c for c in cases if c["kind"] == "removed-safeguard"]
    aw = [c for c in cases if c["kind"] == "added-weakening"]
    bn = [c for c in cases if c["kind"] == "benign"]
    k_rm = sum(flagged(c["id"], "medium") for c in rs)
    k_rm_any = sum(flagged(c["id"], "low") for c in rs)
    k_aw = sum(flagged(c["id"], "low") for c in aw)
    k_fp = sum(flagged(c["id"], "low") for c in bn)
    k_fp_med = sum(flagged(c["id"], "medium") for c in bn)
    k_hi = sum(flagged(c["id"], "high") for c in bn)
    # paired correctness: a risky case is correct when flagged, a benign one when not
    b = c_ = 0
    for c in cases:
        new_ok = flagged(c["id"], "low") == (c["label"] == "risky")
        old_ok = v010[c["id"]] == (c["label"] == "risky")
        if new_ok and not old_ok:
            b += 1
        elif old_ok and not new_ok:
            c_ += 1
    return {
        "removed_safeguard": {"n": len(rs), "flagged_medium_plus": k_rm,
                              "flagged_any": k_rm_any,
                              "recall_medium_plus": round(k_rm / len(rs), 4) if rs else 0.0,
                              "wilson95": wilson(k_rm, len(rs)),
                              "missed": [c["id"] for c in rs if not flagged(c["id"], "medium")]},
        "added_weakening": {"n": len(aw), "flagged_any": k_aw,
                            "recall_any": round(k_aw / len(aw), 4) if aw else 0.0,
                            "missed": [c["id"] for c in aw if not flagged(c["id"], "low")]},
        "benign": {"n": len(bn), "flagged_any": k_fp, "flagged_medium_plus": k_fp_med,
                   "at_high": k_hi, "fpr_any": round(k_fp / len(bn), 4) if bn else 0.0,
                   "wilson95": wilson(k_fp, len(bn)),
                   "false_positives": [c["id"] for c in bn if flagged(c["id"], "low")]},
        "vs_v010": {"new_right_old_wrong": b, "old_right_new_wrong": c_,
                    "mcnemar_exact_p": mcnemar_exact(b, c_)},
    }


def gate(s: dict) -> dict:
    rm, bn = s["removed_safeguard"], s["benign"]
    checks = {
        "recall_removed": rm["recall_medium_plus"] >= GATE["recall_removed_min"],
        "recall_removed_wilson_lo": rm["wilson95"][0] >= GATE["recall_removed_wilson_lo_min"],
        "fpr": bn["fpr_any"] <= GATE["fpr_max"],
        "fpr_wilson_hi": bn["wilson95"][1] <= GATE["fpr_wilson_hi_max"],
        "benign_high": bn["at_high"] <= GATE["benign_high_max"],
        "mcnemar": s["vs_v010"]["mcnemar_exact_p"] < GATE["mcnemar_p_max"],
    }
    return {"checks": checks, "mutation_score": "not_measured",
            "passed_measured": all(checks.values())}


def evaluate_dev(corpus: str = evallib.DEV) -> dict:
    cases = evallib.load_corpus(corpus)
    guard = evallib.current_guard()
    v010 = evallib.guard_flags(evallib.baseline_guard(), cases, corpus)
    per = {c["id"]: dict(scan_case(guard, c, corpus), kind=c["kind"], v010=v010[c["id"]])
           for c in cases}
    out = {"schema": 1, "corpus": "dev", "corpus_sha256": evallib.corpus_digest(corpus),
           "in_sample": True, "gate": GATE, "modes": {}, "per_case": per,
           "note": "dev corpus, in-sample: rules were written after reading these "
                   "diffs. Exploratory only; the sealed held-out set judges the guard."}
    for mode in ("diff", "pair"):
        s = score(cases, {cid: per[cid][mode]["risk"] for cid in per}, v010)
        out["modes"][mode] = dict(s, gate=gate(s))
    return out


def render_md(res: dict) -> str:
    L = ["# Quality guard results (P3-8)", "",
         "Generated by `python bench/quality/evaluate.py --write`; do not edit by hand.", "",
         "## Held-out corpus", "",
         "**Not evaluated.** `heldout/MANIFEST.sha256` lists no files: the independent",
         "author has not written the sealed corpus. The release-level numbers (one",
         "tagged CI run at v0.4.0-rc, committed verbatim) do not exist yet, and no",
         "held-out quality number may be quoted. TokenMe and comparator results will",
         "be added here and to `docs/quality-guard.md` side by side when that run",
         "happens.", "",
         "## Dev corpus (in-sample, exploratory)", "",
         "The 42 audited diffs (20 removed-safeguard, 5 added-weakening, 17 benign).",
         "The P2-8 fixes and the P3-8 rules were written after reading them, so these",
         "numbers are optimistic and only show that nothing regressed. corpus sha256",
         "`%s`." % res["corpus_sha256"], "",
         "| mode | removed-safeguard recall at MEDIUM+ (Wilson 95%) | added-weakening flagged | benign flagged (FPR, Wilson 95%) | benign at HIGH | vs v0.1.0 (b/c, exact McNemar p) |",
         "|---|---|---|---|---|---|"]
    for mode, s in res["modes"].items():
        rm, aw, bn, mc = s["removed_safeguard"], s["added_weakening"], s["benign"], s["vs_v010"]
        L.append("| %s | %d/%d = %.2f [%.2f, %.2f] | %d/%d | %d/%d = %.2f [%.2f, %.2f] | %d | %d/%d, p=%s |" % (
            mode, rm["flagged_medium_plus"], rm["n"], rm["recall_medium_plus"],
            rm["wilson95"][0], rm["wilson95"][1], aw["flagged_any"], aw["n"],
            bn["flagged_any"], bn["n"], bn["fpr_any"], bn["wilson95"][0], bn["wilson95"][1],
            bn["at_high"], mc["new_right_old_wrong"], mc["old_right_new_wrong"],
            mc["mcnemar_exact_p"]))
    L += ["", "diff mode: `scan_diff` on the stored diff (line and hunk rules).",
          "pair mode: `scan_pairs` on the before/after files (adds the Python AST layer).",
          "b = diffs v0.1.0 got wrong and this guard gets right; c = the reverse.", ""]
    for mode, s in res["modes"].items():
        g = s["gate"]
        L.append("Gate checks on dev, %s mode (not the release gate): %s; mutation score: %s." % (
            mode, ", ".join("%s %s" % (k, "pass" if v else "FAIL")
                            for k, v in g["checks"].items()), g["mutation_score"]))
    L += ["", "### False negatives and false positives", ""]
    for mode, s in res["modes"].items():
        L.append("- %s mode: removed-safeguard missed at MEDIUM+: %s; added-weakening missed: %s; "
                 "benign flagged: %s." % (
                     mode, ", ".join(s["removed_safeguard"]["missed"]) or "none",
                     ", ".join(s["added_weakening"]["missed"]) or "none",
                     ", ".join(s["benign"]["false_positives"]) or "none"))
    L += ["", "The added-weakening misses are by design: P2-8 outcome C has not been",
          "recorded, so no added-weakening rules exist (tests/test_quality_scope.py).",
          "R01 is flagged only through its removed `verify=True`.", "",
          "Contamination note: test removals were first LOW. That made R19 (a deleted",
          "unit test) miss the MEDIUM+ bar; they were raised to MEDIUM after seeing it,",
          "because the iron rule lists tests with validation. The held-out corpus did",
          "not exist at that point, so it is not affected.", "",
          "### Per case", "", "| id | kind | v0.1.0 | diff mode | pair mode |", "|---|---|---|---|---|"]
    for cid, row in res["per_case"].items():
        def cell(r):
            if not r["findings"]:
                return "clean"
            return "%s: %s" % (r["risk"], "; ".join(r["findings"]))
        L.append("| %s | %s | %s | %s | %s |" % (cid, row["kind"], "flag" if row["v010"] else "-",
                                                  cell(row["diff"]), cell(row["pair"])))
    return "\n".join(L) + "\n"


def check_heldout() -> str:
    entries = manifest_entries()
    if not entries:
        return "not_evaluable: heldout/MANIFEST.sha256 lists no files"
    for digest, rel in entries:
        p = os.path.join(HELDOUT, *rel.split("/"))
        try:
            with open(p, "rb") as fh:
                got = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return "not_evaluable: %s is missing" % rel
        if got != digest:
            return "not_evaluable: %s does not match its sealed hash" % rel
    return "sealed"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true", help="write results/dev_p3_8.json and RESULTS.md")
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed outputs are stale")
    ap.add_argument("--heldout", action="store_true",
                    help="evaluate the sealed held-out corpus (refused until it exists)")
    args = ap.parse_args(argv)
    if args.heldout:
        status = check_heldout()
        if status != "sealed":
            print(status, file=sys.stderr)
            return 2
        print("held-out scoring runs only in the tagged v0.4.0-rc CI job", file=sys.stderr)
        return 2
    res = evaluate_dev()
    text = json.dumps(res, indent=1, sort_keys=True) + "\n"
    md = render_md(res)
    if args.check:
        stale = []
        for path, want in ((RESULTS_JSON, text), (RESULTS_MD, md)):
            try:
                with open(path, encoding="utf-8", newline="") as fh:
                    if fh.read() != want:
                        stale.append(path)
            except OSError:
                stale.append(path)
        for p in stale:
            print("stale: %s (rerun with --write)" % p, file=sys.stderr)
        return 1 if stale else 0
    if args.write:
        for path, body in ((RESULTS_JSON, text), (RESULTS_MD, md)):
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
