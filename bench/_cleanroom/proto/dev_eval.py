#!/usr/bin/env python3
"""Run tokenme_compress over the dev manifest and report tokens, anchors,
idempotence, recall round-trips and latency.  Dev corpus only.

usage: python dev_eval.py [--manifest dev_manifest.json] [--out DIR] [--cli]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tokenme_compress as tc  # noqa: E402

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def norm(text: str) -> str:
    return "\n".join(tc._norm_line(l) for l in text.split("\n"))


def o200k(text: str) -> int:
    import tiktoken  # dev tool: tiktoken required for the report
    enc = tiktoken.get_encoding("o200k_base")
    return len(enc.encode(tc._token_safe(text), disallowed_special=()))


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p / 100.0
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(HERE / "dev_manifest.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--home", default=None)
    ap.add_argument("--cli", action="store_true", help="also time the CLI (subprocess per call)")
    ap.add_argument("--repeat", type=int, default=3)
    args = ap.parse_args()
    man = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    roots = man["roots"]
    home = args.home or os.environ.get("TOKENME_HOME") or str(HERE / "home")
    os.environ["TOKENME_HOME"] = home
    rows = []
    lat = []
    cli_lat = []
    tc.count_tokens("warm up")  # load tiktoken once; per-call latency below is warm
    for fx in man["fixtures"]:
        root, rel = fx["path"].split("/", 1)
        path = Path(roots[root]) / rel
        raw = path.read_bytes()
        text = raw.decode("utf-8", "surrogateescape")
        samples = []
        out_bytes = res = None
        for _ in range(max(1, args.repeat)):
            t0 = time.perf_counter()
            out_bytes, res = tc.compress_bytes(raw, fx["command"], fx.get("exit"), home=home)
            samples.append((time.perf_counter() - t0) * 1000)
        lat.extend(samples)
        out_text = out_bytes.decode("utf-8", "surrogateescape")
        raw_t, out_t = o200k(text), o200k(out_text)
        # external anchors from the manifest
        nraw, nout = norm(text), norm(out_text)
        kept = total = 0
        lost = []
        for rx in fx["must_keep"]:
            for m in dict.fromkeys(m.group(0) for m in re.finditer(rx, nraw)):
                total += 1
                if m in nout:
                    kept += 1
                else:
                    lost.append(m[:70])
        # idempotence and determinism
        again, res2 = tc.compress_bytes(out_bytes, fx["command"], fx.get("exit"), home=home)
        idem = again == out_bytes
        det = tc.compress_bytes(raw, fx["command"], fx.get("exit"), home=home)[0] == out_bytes
        recall_ok = None
        if res.recall_id:
            full = tc.recall(res.recall_id, home=home)
            n_lines = raw.count(b"\n") + (0 if raw.endswith(b"\n") else 1)
            a, b = max(1, n_lines // 3), max(1, (2 * n_lines) // 3)
            exp = b"".join(raw.split(b"\n")[i] + b"\n" for i in range(a - 1, min(b, n_lines)))
            if b >= n_lines and not raw.endswith(b"\n"):
                exp = exp[:-1]
            recall_ok = full == raw and tc.recall(res.recall_id, "%d:%d" % (a, b), home=home) == exp
        if args.cli:
            cmd = [sys.executable, str(HERE / "tokenme_compress.py"), "--command", fx["command"]]
            if fx.get("exit") is not None:
                cmd += ["--exit-code", str(fx["exit"])]
            t0 = time.perf_counter()
            cp = subprocess.run(cmd, input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=dict(os.environ, TOKENME_HOME=home))
            cli_lat.append((time.perf_counter() - t0) * 1000)
            if cp.stdout != out_bytes:
                lost.append("CLI output differs from library output")
        rows.append({
            "id": fx["id"], "command": fx["command"], "kind": res.kind, "applied": res.applied,
            "reason": res.reason, "raw_o200k": raw_t, "out_o200k": out_t,
            "saved_pct": round(100.0 * (raw_t - out_t) / raw_t, 1) if raw_t else 0.0,
            "anchors_kept": kept, "anchors_total": total, "lost": lost, "gate_anchors": "%d/%d" % (
                res.anchors_kept, res.anchors_total), "idempotent": idem, "deterministic": det,
            "recall_ok": recall_ok, "expect": fx.get("expect"), "ms_p50": round(statistics.median(samples), 2)})
    # report
    lines = ["| fixture | kind | raw o200k | out o200k | saved% | anchors kept/total | gate anchors | passthrough reason | idem | recall |",
             "|---|---|---:|---:|---:|---:|---:|---|---|---|"]
    for r in rows:
        lines.append("| %s | %s | %d | %d | %.1f | %d/%d | %s | %s | %s | %s |" % (
            r["id"], r["kind"], r["raw_o200k"], r["out_o200k"], r["saved_pct"], r["anchors_kept"],
            r["anchors_total"], r["gate_anchors"], "" if r["applied"] else r["reason"],
            "y" if r["idempotent"] else "NO", "-" if r["recall_ok"] is None else ("y" if r["recall_ok"] else "NO")))
    tot_raw = sum(r["raw_o200k"] for r in rows)
    tot_out = sum(r["out_o200k"] for r in rows)
    ak = sum(r["anchors_kept"] for r in rows)
    at = sum(r["anchors_total"] for r in rows)
    lines.append("| **total (%d fixtures, %d compressed)** | | %d | %d | %.1f | %d/%d | | | | |" % (
        len(rows), sum(1 for r in rows if r["applied"]), tot_raw, tot_out,
        100.0 * (tot_raw - tot_out) / tot_raw, ak, at))
    summary = {
        "fixtures": len(rows), "compressed": sum(1 for r in rows if r["applied"]),
        "raw_o200k": tot_raw, "out_o200k": tot_out, "anchors": "%d/%d" % (ak, at),
        "all_idempotent": all(r["idempotent"] for r in rows),
        "all_deterministic": all(r["deterministic"] for r in rows),
        "recall_roundtrips": "%d/%d" % (sum(1 for r in rows if r["recall_ok"]),
                                        sum(1 for r in rows if r["recall_ok"] is not None)),
        "lib_ms_p50": round(pct(lat, 50), 2), "lib_ms_p95": round(pct(lat, 95), 2),
        "lib_ms_max": round(max(lat), 2), "lib_samples": len(lat),
    }
    if cli_lat:
        summary.update({"cli_ms_p50": round(pct(cli_lat, 50), 1), "cli_ms_p95": round(pct(cli_lat, 95), 1),
                        "cli_samples": len(cli_lat)})
    report = "\n".join(lines) + "\n\n" + json.dumps(summary, indent=1) + "\n"
    lost = [(r["id"], r["lost"]) for r in rows if r["lost"]]
    if lost:
        report += "\nLOST ANCHORS:\n" + "\n".join("%s: %s" % x for x in lost) + "\n"
    sys.stdout.write(report)
    if args.out:
        Path(args.out).mkdir(parents=True, exist_ok=True)
        Path(args.out, "dev_results.md").write_text(report, encoding="utf-8")
        Path(args.out, "dev_results.json").write_text(json.dumps({"rows": rows, "summary": summary}, indent=1),
                                                      encoding="utf-8")
    return 0 if not lost and summary["all_idempotent"] else 1


if __name__ == "__main__":
    sys.exit(main())
