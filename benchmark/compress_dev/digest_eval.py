"""Exploratory measurement of the digest level (tokenme/compress/digest.py).

usage: python benchmark/compress_dev/digest_eval.py [--captures DIR] [--out FILE]

1. The h2h seed corpus (bench/offline/corpus_heldout), scored by
   bench/offline/score.py with the arms raw, tail-20, tokenme (the default,
   digest level) and tokenme-safe. Fact recall uses the corpus's must-survive facts.
   The seed is in-sample: the safe level's thresholds were tuned with it in
   view, and the digest was written after its facts were known.
2. Optionally a directory of local captures (DIR/index.tsv: id<TAB>exit
   code<TAB>command, and DIR/<id>.txt), compressed at both levels with the
   exit code known and no host cap. Only per-item token counts and decision
   reasons are written; no capture content and no repository name.

No model is called. Output: JSON on stdout or in FILE. Not a claim and not
a gate: the P3-4 offline gate is the only evidence that counts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench", "offline"))

import score  # noqa: E402
from tokenme import compress as tc  # noqa: E402

SEED_ARMS = ("raw", "tail-20", "tokenme", score.SAFE_ARM)


def _pct(a, b):
    return round(100.0 * a / b, 2) if b else 0.0


def seed():
    res = score.score(arms=SEED_ARMS)
    agg = {}
    items = []
    for row in res["rows"]:
        if row["arm"] in ("tokenme", score.SAFE_ARM):
            items.append({k: row[k] for k in ("arm", "id", "kind", "reachable", "raw_tok",
                                               "out_tok", "saved_pct", "facts", "facts_kept",
                                               "status")})
        for scope in (("all", "reachable") if row["reachable"] else ("all",)):
            a = agg.setdefault(row["arm"], {}).setdefault(
                scope, {"items": 0, "raw": 0, "out": 0, "fact_safe": 0, "lossy_items": 0})
            a["items"] += 1
            a["raw"] += row["raw_tok"]
            a["out"] += row["out_tok"]
            a["fact_safe"] += row["fact_safe_saved"]
            a["lossy_items"] += int(row["lossy"])
    for arms in agg.values():
        for a in arms.values():
            a["saved_pct"] = _pct(a["raw"] - a["out"], a["raw"])
            a["fact_safe_saved_pct"] = _pct(a["fact_safe"], a["raw"])
    return {"corpus": res["corpus"], "token_method": res["token_method"],
            "summary": agg, "items": items}


def captures(directory):
    home = tempfile.mkdtemp(prefix="tokenme-digest-eval-")
    rows = []
    with open(os.path.join(directory, "index.tsv"), encoding="utf-8") as fh:
        for n, line in enumerate(fh):
            iid, code, command = line.rstrip("\n").split("\t", 2)
            with open(os.path.join(directory, iid + ".txt"), "rb") as f:
                raw = f.read()
            if not raw.strip():
                continue
            raw_tok = tc.count_tokens(raw.decode("utf-8", "surrogateescape"))[0]
            row = {"item": "capture_%02d" % n, "program": command.split()[0],
                   "raw_tok": raw_tok}
            for lvl in ("safe", "digest"):
                r = tc.compress(raw, command, int(code), home=home, level=lvl)
                out = r.out_tokens if r.applied else raw_tok
                row[lvl] = {"out_tok": out, "saved_pct": _pct(raw_tok - out, raw_tok),
                            "kind": r.kind, "reason": r.reason.split(":")[0]}
            rows.append(row)
    small = [r for r in rows if r["raw_tok"] < 20000]

    def total(rs, lvl):
        raw = sum(r["raw_tok"] for r in rs)
        return {"items": len(rs), "raw": raw,
                "saved_pct": _pct(sum(r["raw_tok"] - r[lvl]["out_tok"] for r in rs), raw)}

    return {"items": rows,
            "summary": {"all": {"safe": total(rows, "safe"), "digest": total(rows, "digest")},
                        "under_20k_tokens": {"safe": total(small, "safe"),
                                             "digest": total(small, "digest")}}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--captures", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    out = {"status": "exploratory; seed is in-sample; not a claim and not a gate",
           "seed": seed()}
    if args.captures:
        out["captures"] = captures(args.captures)
    text = json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
