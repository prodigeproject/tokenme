"""Summaries over a results JSON: aggregate saving, fact recall, lossy items,
fact-safe saving (tokens saved only on items whose facts all survived, as a
share of all raw tokens), and median per-item saving. Prose excluded."""
import json, statistics, sys
from pathlib import Path

H = Path(__file__).resolve().parent
rows = [r for r in json.loads((H / sys.argv[1]).read_text(encoding="utf-8")) if r["kind"] != "prose"]
order = list(dict.fromkeys(r["adapter"] for r in rows))
out = []
for a in order:
    rs = [r for r in rows if r["adapter"] == a]
    raw = sum(r["raw_tok"] for r in rs)
    o = sum(r["out_tok"] for r in rs)
    safe = sum(r["raw_tok"] - r["out_tok"] for r in rs if r["facts_kept"] == r["facts"])
    out.append({
        "adapter": a, "items": len(rs), "raw": raw, "out": o,
        "saved_pct": round(100 * (raw - o) / raw, 1),
        "fact_recall_pct": round(100 * sum(r["facts_kept"] for r in rs) / sum(r["facts"] for r in rs), 1),
        "lossy_items": sum(r["facts_kept"] < r["facts"] for r in rs),
        "fact_safe_saved_pct": round(100 * safe / raw, 1),
        "median_item_saved_pct": round(statistics.median(r["saved_pct"] for r in rs), 1),
        "net_negative_items": sum(r["out_tok"] > r["raw_tok"] for r in rs),
    })
print(f"{'adapter':18} {'saved%':>7} {'recall%':>8} {'lossy':>6} {'safe%':>6} {'median%':>8} {'neg':>4}")
for x in out:
    print(f"{x['adapter']:18} {x['saved_pct']:>7} {x['fact_recall_pct']:>8} {x['lossy_items']:>6} {x['fact_safe_saved_pct']:>6} {x['median_item_saved_pct']:>8} {x['net_negative_items']:>4}")
(H / ("summary_" + sys.argv[1])).write_text(json.dumps(out, indent=1), encoding="utf-8")
