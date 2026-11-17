"""Analyse a h2h_claude run directory (every <arm>/<task>/r<k>/score.json).

usage: python benchmark/h2h_claude/analyze.py RUN_DIR [--json OUT] [--md OUT]

Per arm: pass rate, mean cost, mean tokens (total, output), mean tool-result
chars seen by the model, mechanism engagement. Against baseline: paired
difference per (task, rep), averaged per task, bootstrap 95% CI over tasks
(10,000 resamples, seed 0). Decision rule from PROTOCOL.md.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import re
import statistics as st

ARMS = ("baseline", "tokenme", "tokenme_digest", "rtk", "ponytail", "caveman")


def load(run_dir):
    rows = []
    for p in glob.glob(os.path.join(run_dir, "*", "*", "r*", "score.json")):
        rows.append(json.load(open(p, encoding="utf-8")))
    return rows


def boot(vals, rounds=10000, seed=0):
    if len(vals) < 2:
        return None
    rnd = random.Random(seed)
    ms = sorted(st.mean(rnd.choice(vals) for _ in vals) for _ in range(rounds))
    return [ms[int(0.025 * rounds)], ms[int(0.975 * rounds) - 1]]


def engaged(r):
    if r["arm"] == "rtk":
        bash = r.get("tool_results", {}).get("bash", [])
        g = r.get("rtk_gain", "")
        m = re.search(r"(?i)tokens saved[^0-9]*([0-9][0-9,.]*)\s*([KM]?)", g)
        saved = 0.0
        if m:
            saved = float(m.group(1).replace(",", "")) * {"": 1, "K": 1e3, "M": 1e6}[m.group(2)]
        m2 = re.search(r"Total commands:\s*(\d+)", g)
        return {"bash_calls": len(bash), "engaged": saved > 0, "rtk_saved_tokens": saved,
                "rewrites_visible": int(m2.group(1)) if m2 else 0}
    if r["arm"].startswith("tokenme"):
        ev = r.get("tokenme_events") or {}
        tr = sum(v for k, v in ev.items() if "transform" in k)
        return {"bash_calls": len(r.get("tool_results", {}).get("bash", [])), "engaged": tr > 0,
                "transforms": tr, "skips": {k: v for k, v in ev.items() if k.startswith("skipped")}}
    return {"bash_calls": len(r.get("tool_results", {}).get("bash", []))}


def summarize(rows):
    by = {}
    for r in rows:
        by.setdefault(r["arm"], []).append(r)
    base = {(r["task"], r["rep"]): r for r in by.get("baseline", [])}
    tasks = sorted({r["task"] for r in rows})
    out = {"arms": {}, "n_rows": len(rows), "tasks": tasks}
    for arm in ARMS:
        rs = by.get(arm, [])
        if not rs:
            continue
        eng = [engaged(r) for r in rs]
        a = {"cells": len(rs), "pass": sum(bool(r["check"].get("pass")) for r in rs),
             "cost_usd_mean": st.mean(r["cost_usd"] or 0 for r in rs),
             "tokens_mean": st.mean(r["total_tokens"] for r in rs),
             "output_mean": st.mean(r["output"] for r in rs),
             "tool_chars_mean": st.mean(r["tool_results"]["chars"] for r in rs),
             "turns_mean": st.mean(r["num_turns"] or 0 for r in rs),
             "bash_calls": sum(e["bash_calls"] for e in eng),
             "cells_engaged": sum(bool(e.get("engaged")) for e in eng)
             if arm in ("rtk", "tokenme", "tokenme_digest") else None}
        if arm == "rtk":
            a["rtk_saved_tokens_total"] = sum(e["rtk_saved_tokens"] for e in eng)
            a["rtk_commands_handled"] = sum(e["rewrites_visible"] for e in eng)
        if arm.startswith("tokenme"):
            a["transforms"] = sum(e["transforms"] for e in eng)
            sk = {}
            for e in eng:
                for k, v in e["skips"].items():
                    sk[k] = sk.get(k, 0) + v
            a["skips"] = sk
        if arm != "baseline":
            for metric in ("cost_usd", "total_tokens", "output", "tool_chars"):
                per_task = []
                for t in tasks:
                    d = []
                    for r in rs:
                        b = base.get((r["task"], r["rep"]))
                        if r["task"] != t or not b:
                            continue
                        get = (lambda x: x["tool_results"]["chars"]) if metric == "tool_chars" \
                            else (lambda x, m=metric: x[m] or 0)
                        bv = get(b)
                        if bv:
                            d.append(100.0 * (get(r) - bv) / bv)
                    if d:
                        per_task.append(st.mean(d))
                a["vs_baseline_%s_pct" % metric] = {
                    "mean_over_tasks": st.mean(per_task) if per_task else None,
                    "ci95": boot(per_task), "per_task": dict(zip(tasks, per_task))}
            ci = a["vs_baseline_cost_usd_pct"]["ci95"]
            bpass = sum(bool(r["check"].get("pass")) for r in by["baseline"])
            saves = ci is not None and ci[1] < 0 and a["pass"] >= bpass - 1
            costs_more = ci is not None and ci[0] > 0
            a["verdict"] = ("saves" if saves else "costs more" if costs_more
                            else "no detectable difference")
        out["arms"][arm] = a
    # build-task over-building signal
    out["t7_build"] = {arm: {"slug_loc_mean": st.mean(r["check"].get("slug_loc", 0) for r in rs
                                                       if r["task"] == "t7_build") if any(
        r["task"] == "t7_build" for r in rs) else None} for arm, rs in by.items()}
    out["per_task_pass"] = {arm: {t: sum(bool(r["check"].get("pass")) for r in rs if r["task"] == t)
                                  for t in tasks} for arm, rs in by.items()}
    return out


def md(s):
    L = ["| arm | pass | mean cost $ | Δcost vs base (95% CI) | Δtotal tok | Δoutput tok | "
         "tool chars seen | mechanism engaged | verdict |", "|---|---:|---:|---|---:|---:|---:|---|---|"]
    for arm, a in s["arms"].items():
        def f(m):
            v = a.get("vs_baseline_%s_pct" % m)
            if not v or v["mean_over_tasks"] is None:
                return "—"
            ci = v["ci95"]
            return "%+.1f%%" % v["mean_over_tasks"] + (" [%+.1f, %+.1f]" % tuple(ci) if ci and m == "cost_usd" else "")
        eng = "—" if a["cells_engaged"] is None else "%d/%d cells" % (a["cells_engaged"], a["cells"])
        L.append("| %s | %d/%d | %.4f | %s | %s | %s | %.0f | %s | %s |" % (
            arm, a["pass"], a["cells"], a["cost_usd_mean"], f("cost_usd"), f("total_tokens"),
            f("output"), a["tool_chars_mean"], eng, a.get("verdict", "reference")))
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args(argv)
    s = summarize(load(a.run_dir))
    if a.json:
        open(a.json, "w", encoding="utf-8", newline="\n").write(json.dumps(s, indent=1) + "\n")
    text = md(s)
    if a.md:
        open(a.md, "w", encoding="utf-8", newline="\n").write(text)
    print(text)
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if not kk.startswith("vs_")}
                      for k, v in s["arms"].items()}, indent=1))
    print(json.dumps(s["per_task_pass"]))
    print(json.dumps(s["t7_build"]))


if __name__ == "__main__":
    main()
