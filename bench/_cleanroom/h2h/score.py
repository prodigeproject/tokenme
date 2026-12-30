"""Offline head-to-head: run each compressor adapter over the fixed corpus and
score (a) o200k proxy tokens raw vs compressed and (b) must-survive fact recall.

adapters.json: [{"name", "cmd": [...argv with {input_file} / {command} / {kind}],
                 "stdin": true|false, "env": {...}, "kinds": [optional filter]}]
A non-zero exit or empty output is treated as passthrough (raw kept) and flagged.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

import tiktoken

H = Path(__file__).resolve().parent
C = H / "corpus"
OUT = H / "out"
enc = tiktoken.get_encoding("o200k_base")
tok = lambda s: len(enc.encode(s, disallowed_special=()))


def fact_ok(f, out):
    """Regex fact, or NEAR::<anchor>::<target>: target within 1500 chars after anchor
    (accepts grouped formats such as '[file] a.rs' followed by '  473: ...')."""
    if f.startswith("NEAR::"):
        _, a, t = f.split("::", 2)
        return any(re.search(t, out[m.end():m.end() + 1500]) for m in re.finditer(a, out))
    return re.search(f, out) is not None


def fill(a, item, path):
    return [x.replace("{input_file}", str(path)).replace("{command}", item["command"]).replace("{kind}", item["kind"])
             .replace("{exit}", str(item.get("exit", 0))) for x in a]


def main():
    manifest = json.loads((C / "manifest.json").read_text(encoding="utf-8"))
    adapters = json.loads((H / (sys.argv[1] if len(sys.argv) > 1 else "adapters.json")).read_text(encoding="utf-8"))
    rows = []
    for ad in adapters:
        env = dict(os.environ, **ad.get("env", {}))
        for item in manifest:
            if ad.get("kinds") and item["kind"] not in ad["kinds"]:
                continue
            path = C / f"{item['id']}.txt"
            raw = path.read_text(encoding="utf-8")
            t0 = time.perf_counter()
            status = "ok"
            try:
                p = subprocess.run(fill(ad["cmd"], item, path), input=raw if ad.get("stdin") else None,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   env=env, timeout=60, cwd=ad.get("cwd") or str(H))
                out = p.stdout
                if p.returncode != 0:
                    status = f"exit{p.returncode}"
                if not out.strip():
                    status = "empty->passthrough" if status == "ok" else status + ",empty->passthrough"
                    out = raw
            except Exception as e:  # noqa: BLE001
                status, out = f"error:{type(e).__name__}", raw
            ms = (time.perf_counter() - t0) * 1000
            (OUT / ad["name"]).mkdir(parents=True, exist_ok=True)
            (OUT / ad["name"] / f"{item['id']}.txt").write_text(out, encoding="utf-8")
            kept = [f for f in item["facts"] if fact_ok(f, out)]
            rt, ct = tok(raw), tok(out)
            rows.append({"adapter": ad["name"], "id": item["id"], "kind": item["kind"], "raw_tok": rt,
                         "out_tok": ct, "saved_pct": round(100 * (rt - ct) / rt, 1) if rt else 0.0,
                         "facts": len(item["facts"]), "facts_kept": len(kept),
                         "lost": [f for f in item["facts"] if f not in kept], "status": status, "ms": round(ms)})
    (H / "results.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    # summary
    by = {}
    for r in rows:
        b = by.setdefault(r["adapter"], {"raw": 0, "out": 0, "f": 0, "fk": 0, "n": 0, "bad": 0, "zero_fact_items": 0})
        b["raw"] += r["raw_tok"]; b["out"] += r["out_tok"]; b["f"] += r["facts"]; b["fk"] += r["facts_kept"]
        b["n"] += 1; b["bad"] += r["status"] != "ok"
        b["zero_fact_items"] += r["facts_kept"] < r["facts"]
    print(f"{'adapter':28} {'items':>5} {'raw':>8} {'out':>8} {'saved%':>7} {'recall%':>8} {'lossy_items':>11} {'non_ok':>6}")
    for k, b in by.items():
        print(f"{k:28} {b['n']:>5} {b['raw']:>8} {b['out']:>8} {100*(b['raw']-b['out'])/b['raw']:>7.1f} {100*b['fk']/b['f']:>8.1f} {b['zero_fact_items']:>11} {b['bad']:>6}")
    print()
    print(f"{'item':22}" + "".join(f"{k[:14]:>16}" for k in by))
    for item in manifest:
        line = f"{item['id']:22}"
        for k in by:
            r = next((r for r in rows if r["adapter"] == k and r["id"] == item["id"]), None)
            line += f"{'-':>16}" if r is None else f"{(str(r['saved_pct'])+'%/'+str(r['facts_kept'])+'of'+str(r['facts'])):>16}"
        print(line)


if __name__ == "__main__":
    main()
