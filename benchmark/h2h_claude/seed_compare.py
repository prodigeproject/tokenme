"""Score the h2h seed corpus with RTK (pipe mode), TokenMe safe and digest.

usage: TOKENME_RTK_BIN=... TOKENME_RTK_SHA256=... python benchmark/h2h_claude/seed_compare.py OUT.json

Uses bench/offline/score.py unchanged (its rtk adapter maps a command to an
`rtk pipe -f` filter). In-sample: TokenMe was tuned with this seed in view.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench", "offline"))
import score  # noqa: E402


def main(out):
    res = score.score(arms=("raw", "rtk", "tokenme", score.DIGEST_ARM))
    agg = {}
    for r in res["rows"]:
        for sc in (("all", "reachable") if r["reachable"] else ("all",)):
            a = agg.setdefault(r["arm"], {}).setdefault(sc, {"items": 0, "raw": 0, "out": 0,
                                                             "fact_safe": 0, "lossy_items": 0})
            a["items"] += 1
            a["raw"] += r["raw_tok"]
            a["out"] += r["out_tok"]
            a["fact_safe"] += r["fact_safe_saved"]
            a["lossy_items"] += int(r["lossy"])
    for arms in agg.values():
        for a in arms.values():
            a["saved_pct"] = round(100.0 * (a["raw"] - a["out"]) / a["raw"], 1)
            a["fact_safe_saved_pct"] = round(100.0 * a["fact_safe"] / a["raw"], 1)
    items = [{k: r[k] for k in ("arm", "id", "kind", "reachable", "saved_pct", "facts",
                                "facts_kept", "status")}
             for r in res["rows"] if r["arm"] != "raw"]
    data = {"status": "exploratory, in-sample seed; rtk in pipe mode", "rtk": res["rtk"],
            "summary": agg, "items": items}
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(data, indent=1) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
