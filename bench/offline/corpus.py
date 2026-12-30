"""Held-out tool-output corpus for the P3-4 offline gate: load, label, seal.

A corpus is a directory holding manifest.json:

  {"corpus": name, "status": ..., "prereg_seed": 20261107,
   "items": [{"id", "file", "sha256", "chars", "command", "kind", "tool",
              "shell", "exit", "masked", "host_event", "reachable",
              "reach_reason", "source_repo", "facts": [regex | NEAR::a::b]}]}

`file` is relative to the corpus directory. Facts are the must-survive
strings (failing ids, assertion values, panic locations, file:line, counts,
commit hashes and subjects, changed paths): a regex, or NEAR::<anchor>::<re>
for a target within 1500 chars after the anchor (grouped renderings).

The seal (<corpus>.sha256, sha256sum format) covers manifest.json and every
item file. The facts live in manifest.json, so sealing it before any
compressor runs is what pins them; facts_commit_order() checks that order in
git history (test_facts_before_compressor).

Reachability follows the P1-1 host rules (bench/replay.classify): a Bash
result, exit 0 or a masked exit (so it arrives on PostToolUse), at most
INLINE_CAP_CHARS, and not a file read.

Dev tooling (Python 3.10+); nothing in the runtime package imports it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
ROOT = os.path.dirname(BENCH)
for _p in (ROOT, BENCH):
    if _p not in sys.path:
        sys.path.append(_p)

import replay  # noqa: E402
from tokenme import cmdline, hostcaps  # noqa: E402

HELDOUT_DIR = os.path.join(HERE, "corpus_heldout")
HELDOUT_SEAL = os.path.join(HERE, "corpus_heldout.sha256")
RESULTS_DIR = os.path.join(HERE, "results")
PREREG_SEED = 20261107

# What a confirmatory batch must cover (plan P3-4).
MIN_ITEMS = 60
MIN_REACHABLE = 40
MIN_REPOS = 8
MIN_KINDS = 8


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load(corpus_dir=HELDOUT_DIR):
    with open(os.path.join(corpus_dir, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def item_text(corpus_dir, item):
    with open(os.path.join(corpus_dir, item["file"]), "rb") as f:
        return f.read().decode("utf-8", "surrogateescape")


def fact_ok(fact, out):
    """Regex fact, or NEAR::<anchor>::<target> within 1500 chars after anchor."""
    if fact.startswith("NEAR::"):
        _, a, t = fact.split("::", 2)
        return any(re.search(t, out[m.end():m.end() + 1500]) for m in re.finditer(a, out))
    return re.search(fact, out) is not None


# --------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------

def labels(item, text):
    """host_event, masked, reachable and reach_reason of one item (P1-1)."""
    c = replay.classify({"tool": item.get("tool", "Bash"), "command": item.get("command", ""),
                         "exit_code": item.get("exit"), "output": text}, hostcaps.HOST_CLAUDE)
    return {"host_event": c["event"], "masked": bool(cmdline.masked_exit(item.get("command", ""))),
            "reachable": bool(c["reachable"]), "reach_reason": c["reason"], "chars": len(text)}


def reachable_rule(item, text):
    """The P1-1 rule written out plainly (cross-checks classify in the tests)."""
    if item.get("tool", "Bash") != "Bash" or replay.is_read(item.get("command", "")):
        return False
    code = item.get("exit")
    ok_exit = code == 0 or (code == 1 and replay.benign_exit1(item.get("command", "")))
    return ok_exit and bool(text.strip()) and len(text) <= hostcaps.INLINE_CAP_CHARS


def coverage(manifest):
    """The confirmatory-batch requirements and whether this corpus meets them."""
    items = manifest["items"]
    reach = [i for i in items if i.get("reachable")]
    repos = {i.get("source_repo") for i in items if i.get("source_repo")}
    kinds = {i.get("kind") for i in items}
    checks = {
        "items>=%d" % MIN_ITEMS: len(items) >= MIN_ITEMS,
        "reachable>=%d" % MIN_REACHABLE: len(reach) >= MIN_REACHABLE,
        "repos>=%d" % MIN_REPOS: len(repos) >= MIN_REPOS,
        "kinds>=%d" % MIN_KINDS: len(kinds) >= MIN_KINDS,
        "has_powershell": any(i.get("shell") == "powershell" for i in items),
        "has_masked_exit": any(i.get("masked") and i.get("reachable") for i in items),
        "independent_author": manifest.get("author_role") == "IA",
    }
    return {"items": len(items), "reachable": len(reach), "repos": len(repos),
            "kinds": len(kinds), "checks": checks, "ok": all(checks.values())}


# --------------------------------------------------------------------------
# Seal
# --------------------------------------------------------------------------

def seal_lines(corpus_dir=HELDOUT_DIR):
    """sha256sum lines for manifest.json and every item file, sorted by path."""
    man = load(corpus_dir)
    paths = {"manifest.json"} | {i["file"] for i in man["items"]}
    rows = []
    for rel in sorted(paths):
        rows.append("%s  %s" % (sha256_file(os.path.join(corpus_dir, rel)), rel.replace("\\", "/")))
    return rows


def write_seal(corpus_dir=HELDOUT_DIR, seal_path=HELDOUT_SEAL, header=()):
    body = "".join("# %s\n" % h for h in header) + "\n".join(seal_lines(corpus_dir)) + "\n"
    with open(seal_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    return seal_path


def verify_seal(corpus_dir=HELDOUT_DIR, seal_path=HELDOUT_SEAL):
    """[] when every sealed file matches; else the problems."""
    want = {}
    with open(seal_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            digest, rel = line.split(None, 1)
            want[rel.strip()] = digest
    if not want:
        return ["seal records no files"]
    problems = []
    for rel, digest in sorted(want.items()):
        path = os.path.join(corpus_dir, rel)
        if not os.path.isfile(path):
            problems.append("missing: %s" % rel)
        elif sha256_file(path) != digest:
            problems.append("sha256 differs from the seal: %s" % rel)
    man = load(corpus_dir)
    for item in man["items"]:
        if item["file"] not in want:
            problems.append("item not sealed: %s" % item["file"])
        elif item.get("sha256") and item["sha256"] != want[item["file"]]:
            problems.append("manifest sha256 differs from the seal: %s" % item["id"])
    return problems


def facts_commit_order(repo, facts_paths, scoring_paths):
    """Did the facts land in git before any scoring output? (P3-4)

    Returns {"status": "ok" | "violated" | "not_committed" | "no_git",
    "facts_commit", "first_scoring_commit"}. The first commit adding any of
    *facts_paths* must be a strict ancestor of the first commit touching any
    of *scoring_paths* (one commit holding both is a violation).
    """
    def first_commit(paths):
        try:
            out = subprocess.run(["git", "-C", repo, "log", "--format=%H %ct", "--reverse",
                                  "--", *paths], capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            return None, "no_git"
        line = out.strip().splitlines()[:1]
        return (line[0].split()[0] if line else None), "ok"

    facts, st = first_commit(facts_paths)
    if st == "no_git":
        return {"status": "no_git", "facts_commit": None, "first_scoring_commit": None}
    scoring, _ = first_commit(scoring_paths)
    res = {"facts_commit": facts, "first_scoring_commit": scoring}
    if facts is None:
        res["status"] = "not_committed"
    elif scoring is None:
        res["status"] = "ok"
    elif facts == scoring:
        res["status"] = "violated"          # facts and scores in one commit
    else:
        r = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", facts, scoring])
        res["status"] = "ok" if r.returncode == 0 else "violated"
    return res
