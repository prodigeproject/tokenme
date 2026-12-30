"""Seeded stratified draw of public tasks for pack C (P2-2). Stub tooling.

At least 20 of pack C's 48 tasks come from SWE-bench Verified at a pinned
dataset revision, graded by its official Docker grader on Linux. This tool
does the selection only, offline:

  python bench/tasks/public_draw.py draw --candidates CAND.json --seed SEED \
      --quota noisy_tool=5 --quota reuse_overbuild=5 ...
  python bench/tasks/public_draw.py verify --candidates CAND.json --seed SEED \
      --pack PACK.json

CAND.json is {"dataset", "revision", "candidates": [{"instance_id",
"stratum"}]}. The owner builds it from a local copy of the dataset at the
pinned revision and labels each candidate's stratum *before* the seed is
drawn; this tool never downloads anything. `draw` prints the `public_draw`
record a pack stores: the selection, the quotas, sha256 of the candidates
file and sha256 of the seed. The seed itself is escrowed in the prereg and
revealed at unseal, when `verify` re-runs the draw and must reproduce the
recorded selection exactly.

Not implemented here (stub): fetching the dataset, labelling strata, and
building workspaces at each instance's base commit. Grading goes through
bench/score/score.py's `swebench` gate, which needs the official harness.

Exit codes: 0 ok, 1 verify mismatch, 2 usage error. Dev tooling (3.10+).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys


def seed_sha256(seed):
    return hashlib.sha256(str(seed).encode("utf-8")).hexdigest()


def candidates_sha256(candidates):
    canon = json.dumps(candidates, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canon).hexdigest()


def draw(candidates, seed, quotas):
    """The `public_draw` record: per stratum, a seeded sample of instance ids."""
    by_stratum = {}
    for c in candidates["candidates"]:
        by_stratum.setdefault(c["stratum"], []).append(c["instance_id"])
    selected = {}
    for stratum in sorted(quotas):
        pool = sorted(set(by_stratum.get(stratum, [])))
        n = int(quotas[stratum])
        if n > len(pool):
            raise ValueError("stratum %s: quota %d but only %d candidates"
                             % (stratum, n, len(pool)))
        rng = random.Random("%s:public:%s" % (seed, stratum))
        selected[stratum] = sorted(rng.sample(pool, n))
    return {"dataset": candidates["dataset"], "revision": candidates["revision"],
            "seed_sha256": seed_sha256(seed),
            "candidates_sha256": candidates_sha256(candidates),
            "quotas": {k: int(v) for k, v in sorted(quotas.items())},
            "selected": selected}


def verify(record, candidates, seed):
    """Problems (empty when re-running the draw reproduces *record*)."""
    problems = []
    if record.get("seed_sha256") != seed_sha256(seed):
        problems.append("escrowed seed does not match the recorded seed_sha256")
    if record.get("candidates_sha256") != candidates_sha256(candidates):
        problems.append("candidates file differs from the one the draw used")
    for key in ("dataset", "revision"):
        if record.get(key) != candidates.get(key):
            problems.append("%s differs: %r vs %r" % (key, record.get(key), candidates.get(key)))
    try:
        again = draw(candidates, seed, record.get("quotas") or {})
    except ValueError as exc:
        return problems + [str(exc)]
    if again["selected"] != record.get("selected"):
        problems.append("re-running the draw gives a different selection")
    return problems


def _quotas(items):
    out = {}
    for item in items:
        k, _, v = item.partition("=")
        out[k] = int(v)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("--candidates", required=True)
    d.add_argument("--seed", required=True)
    d.add_argument("--quota", action="append", default=[], help="STRATUM=N")
    v = sub.add_parser("verify")
    v.add_argument("--candidates", required=True)
    v.add_argument("--seed", required=True)
    v.add_argument("--pack", required=True, help="pack.json holding public_draw")
    args = ap.parse_args(argv)
    try:
        with open(args.candidates, encoding="utf-8") as f:
            cand = json.load(f)
        if args.cmd == "draw":
            print(json.dumps(draw(cand, args.seed, _quotas(args.quota)), indent=2,
                             sort_keys=True))
            return 0
        with open(args.pack, encoding="utf-8") as f:
            record = json.load(f).get("public_draw")
    except (OSError, ValueError, KeyError) as exc:
        print("public_draw: %s" % exc, file=sys.stderr)
        return 2
    if not isinstance(record, dict):
        print("public_draw: the pack has no public_draw record", file=sys.stderr)
        return 2
    problems = verify(record, cand, args.seed)
    for p in problems:
        print("MISMATCH: %s" % p)
    print("public_draw verify: %s" % ("FAIL" if problems else "ok"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
