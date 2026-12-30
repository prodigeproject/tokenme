#!/usr/bin/env python3
"""Dev-corpus regression check for tokenme.compress (P3-2).

Runs the library over manifest.json and reports tokens, external anchors
(each fixture's must_keep regexes, matched on the ANSI/CR-normalised raw and
required verbatim in the output), idempotence, determinism and recall
round trips. Every kind is enabled (log and generic are opt-in at runtime).

This is a regression check against the prototype on the corpus its
thresholds were tuned on, not a claim. Prototype reference (o200k):
4,838 of 4,838 anchors kept, 67.6% saved over 64 fixtures.

usage: python benchmark/compress_dev/dev_eval.py [--root NAME=PATH ...]
           [--out DIR] [--home DIR] [--check]

--check exits 1 unless every fixture is present, every anchor is kept,
every output is idempotent and saved% is within 1pp of 67.6%. Token counts
need tiktoken with a cached o200k_base BPE; without it the report says
'~est' and --check refuses to compare saved%.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from tokenme import compress as tc  # noqa: E402
from tokenme.compress import gates, recall  # noqa: E402
from tokenme.compress.patterns import norm_line  # noqa: E402

PROTO_SAVED_PCT = 67.6
PROTO_ANCHORS = (4838, 4838)


def norm(text: str) -> str:
    return "\n".join(norm_line(l) for l in text.split("\n"))


def resolve_roots(manifest: dict, overrides: dict) -> dict:
    out = {}
    for name, value in manifest["roots"].items():
        if name in overrides:
            out[name] = overrides[name]
            continue
        m = re.fullmatch(r"\$\{(\w+)\}", value)
        if m:
            out[name] = os.environ.get(m.group(1), "")
        else:
            out[name] = value if os.path.isabs(value) else os.path.join(ROOT, value)
    return out


def _same_fixtures(rows):
    """saved% here vs the prototype on the fixtures the redactor did not refuse."""
    path = os.path.join(HERE, "prototype_reference.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        ref = {r["id"]: r for r in json.load(fh)["rows"]}
    keep = [r for r in rows if r["reason"] != "secret" and r["id"] in ref]
    raw = sum(r["raw_tokens"] for r in keep)
    if not raw:
        return None
    ours = 100.0 * (raw - sum(r["out_tokens"] for r in keep)) / raw
    theirs = 100.0 * (raw - sum(ref[r["id"]]["out_o200k"] for r in keep)) / raw
    return {"fixtures": len(keep), "saved_pct": round(ours, 2), "prototype_saved_pct": round(theirs, 2),
            "delta_pp": round(ours - theirs, 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--manifest", default=os.path.join(HERE, "manifest.json"))
    ap.add_argument("--root", action="append", default=[], metavar="NAME=PATH")
    ap.add_argument("--out", default=None)
    ap.add_argument("--home", default=None, help="recall store (default: a temp dir)")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    with open(args.manifest, encoding="utf-8") as fh:
        man = json.load(fh)
    overrides = dict(r.split("=", 1) for r in args.root)
    roots = resolve_roots(man, overrides)
    home = args.home or tempfile.mkdtemp(prefix="tm-compress-dev-")
    rows, absent = [], []
    method = None
    for fx in man["fixtures"]:
        root, rel = fx["path"].split("/", 1)
        path = os.path.join(roots.get(root) or "", rel)
        if not roots.get(root) or not os.path.isfile(path):
            absent.append(fx["id"])
            continue
        with open(path, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8", "surrogateescape")
        out_bytes, res = tc.compress_bytes(raw, fx["command"], fx.get("exit"), home=home,
                                           kinds=["all"])
        out_text = out_bytes.decode("utf-8", "surrogateescape")
        raw_t, m1 = gates.count_tokens(text)
        out_t, m2 = gates.count_tokens(out_text)
        method = method or m1
        nraw, nout = norm(text), norm(out_text)
        kept = total = 0
        lost = []
        for rx in fx["must_keep"]:
            for hit in dict.fromkeys(mm.group(0) for mm in re.finditer(rx, nraw)):
                total += 1
                if hit in nout:
                    kept += 1
                else:
                    lost.append(hit[:70])
        again, _ = tc.compress_bytes(out_bytes, fx["command"], fx.get("exit"), home=home,
                                     kinds=["all"])
        det = tc.compress_bytes(raw, fx["command"], fx.get("exit"), home=home,
                                kinds=["all"])[0] == out_bytes
        recall_ok = None
        if res.recall_id:
            recall_ok = recall.read(res.recall_id, home=home) == raw
        rows.append({"id": fx["id"], "kind": res.kind, "applied": res.applied,
                     "reason": res.reason, "raw_tokens": raw_t, "out_tokens": out_t,
                     "saved_pct": round(100.0 * (raw_t - out_t) / raw_t, 1) if raw_t else 0.0,
                     "anchors_kept": kept, "anchors_total": total, "lost": lost,
                     "idempotent": again == out_bytes, "deterministic": det,
                     "recall_ok": recall_ok})
    tot_raw = sum(r["raw_tokens"] for r in rows)
    tot_out = sum(r["out_tokens"] for r in rows)
    ak = sum(r["anchors_kept"] for r in rows)
    at = sum(r["anchors_total"] for r in rows)
    saved = round(100.0 * (tot_raw - tot_out) / tot_raw, 2) if tot_raw else 0.0
    summary = {"fixtures": len(rows), "absent": absent, "compressed": sum(r["applied"] for r in rows),
               "raw_tokens": tot_raw, "out_tokens": tot_out, "saved_pct": saved,
               "token_method": method, "anchors": [ak, at],
               "all_idempotent": all(r["idempotent"] for r in rows),
               "all_deterministic": all(r["deterministic"] for r in rows),
               "recall_roundtrips": [sum(1 for r in rows if r["recall_ok"]),
                                     sum(1 for r in rows if r["recall_ok"] is not None)],
               "prototype_reference": {"saved_pct": PROTO_SAVED_PCT, "anchors": list(PROTO_ANCHORS)},
               "redactor_refusals": [r["id"] for r in rows if r["reason"] == "secret"],
               "same_fixtures_vs_prototype": _same_fixtures(rows),
               "status": "dev corpus regression check; thresholds tuned on this corpus; not a claim"}
    lines = ["| fixture | kind | raw | out | saved% | anchors | reason | idem |", "|---|---|---:|---:|---:|---:|---|---|"]
    for r in rows:
        lines.append("| %s | %s | %d | %d | %.1f | %d/%d | %s | %s |" % (
            r["id"], r["kind"], r["raw_tokens"], r["out_tokens"], r["saved_pct"], r["anchors_kept"],
            r["anchors_total"], "" if r["applied"] else r["reason"], "y" if r["idempotent"] else "NO"))
    sys.stdout.write("\n".join(lines) + "\n\n" + json.dumps(summary, indent=1) + "\n")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "dev_results.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"summary": summary, "rows": rows}, fh, indent=1)
            fh.write("\n")
    if not args.check:
        return 0
    problems = []
    if absent:
        problems.append("%d fixtures absent" % len(absent))
    if ak != at:
        problems.append("anchors lost: %d of %d kept" % (ak, at))
    if not summary["all_idempotent"]:
        problems.append("not idempotent")
    if method != "tiktoken:o200k_base":
        problems.append("saved%% not comparable: counts are %s, not o200k" % method)
    elif abs(saved - PROTO_SAVED_PCT) > 1.0:
        # the gate is the overall figure, as specified; the same-fixture
        # delta is a diagnostic and never turns a miss into a pass
        problems.append("saved %.2f%% is more than 1pp from %.1f%%" % (saved, PROTO_SAVED_PCT))
        same = summary["same_fixtures_vs_prototype"]
        if same and summary["redactor_refusals"]:
            sys.stderr.write(
                "dev_eval: NOTE (diagnostic only): %d fixture(s) were refused by the P3-3 "
                "redactor; on the other %d fixtures the delta is %+.2fpp.\n" % (
                    len(summary["redactor_refusals"]), same["fixtures"], same["delta_pp"]))
    for p in problems:
        sys.stderr.write("dev_eval: FAIL: %s\n" % p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
