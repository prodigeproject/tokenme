"""Offline scorer for the P3-4 held-out corpus (port of bench/_cleanroom/h2h/score.py).

Runs every arm over every corpus item and scores, per item, o200k tokens
(raw vs arm output) and must-survive fact recall:

  raw            the output unchanged (self-test: recall 100%, saved 0%)
  tail-20        the last 20 lines
  head-60        the first 60 lines
  lm-head, lm-tail, lm-headtail
                 length-matched naive controls: as many leading / trailing /
                 leading+trailing lines as fit in the TokenMe output's length
                 (chars), so they spend the same budget as TokenMe
  rtk            `rtk pipe -f <filter>` from a pinned external binary
                 (TOKENME_RTK_BIN plus TOKENME_RTK_SHA256; the arm is
                 'unavailable' otherwise). A black-box run: no rtk code here.
  tokenme        tokenme.compress in-process exactly as the P3-5 hook runs it
                 on reachable items (host_event PostToolUse, the calibrated
                 '~est' counter, policy_state.accept margin); on other items
                 as the CLI runs it with the recorded exit code. Run 3 times;
                 the outputs must be byte-identical (determinism).

Token counts use tokenme.estimate.count: o200k_base when tiktoken and its
BPE are cached, else '~est' (the result records which; the gate needs
o200k). Output: results/<name>.json with one row per (arm, item).

  python bench/offline/score.py [--corpus DIR] [--name NAME] [--arms a,b]

Dev tooling (Python 3.10+).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.append(HERE)

import corpus  # noqa: E402
from tokenme import estimate, hostcaps  # noqa: E402

ARMS = ("raw", "tail-20", "head-60", "lm-head", "lm-tail", "lm-headtail", "rtk", "tokenme")
LENGTH_MATCHED = ("lm-head", "lm-tail", "lm-headtail")
# The "tokenme" arm runs the product default level (digest since it became the
# default). Opt-in reference arm, not in ARMS, so it never enters the gate:
SAFE_ARM = "tokenme-safe"
DETERMINISM_RUNS = 3


def count(text):
    estimate.quiet_notice()
    return estimate.count(text or "")


# --------------------------------------------------------------------------
# Naive arms
# --------------------------------------------------------------------------

def _lines(text):
    return text.split("\n")


def head(text, n):
    return "\n".join(_lines(text)[:n])


def tail(text, n):
    lines = _lines(text)
    if lines and lines[-1] == "":
        lines = lines[:-1]
    return "\n".join(lines[-n:]) + ("\n" if text.endswith("\n") else "")


def length_matched(text, budget, mode):
    """Whole lines from the head, the tail or both (alternating), up to
    *budget* chars (the TokenMe output's length). Raw when it fits."""
    if len(text) <= budget:
        return text
    lines = _lines(text)
    keep_h, keep_t, used = [], [], 0
    i, j = 0, len(lines) - 1
    turn = "h" if mode != "tail" else "t"
    while i <= j:
        nxt = lines[i] if turn == "h" else lines[j]
        if used + len(nxt) + 1 > budget:
            break
        used += len(nxt) + 1
        if turn == "h":
            keep_h.append(nxt)
            i += 1
        else:
            keep_t.append(nxt)
            j -= 1
        if mode == "headtail":
            turn = "t" if turn == "h" else "h"
    return "\n".join(keep_h + list(reversed(keep_t)))


# --------------------------------------------------------------------------
# rtk (pinned external binary, optional)
# --------------------------------------------------------------------------

def rtk_filter(command):
    """The rtk pipe filter for a command (the h2h adapter mapping), or None."""
    argv = command.split()
    if not argv:
        return None
    two = " ".join(argv[:2])
    if argv[0] == "pytest":
        return "pytest"
    if two == "cargo test":
        return "cargo-test"
    if two == "git diff":
        return "git-diff"
    if two == "git status":
        return "git-status"
    if argv[0] in ("rg", "grep"):
        return "grep"
    if argv[0] == "tail" and "log" in command:
        return "log"
    return None


def rtk_binary():
    """(path, sha256) of the pinned rtk binary, or (None, reason)."""
    path, want = os.environ.get("TOKENME_RTK_BIN"), os.environ.get("TOKENME_RTK_SHA256")
    if not path or not os.path.isfile(path):
        return None, "TOKENME_RTK_BIN not set"
    have = corpus.sha256_file(path)
    if not want or have != want.lower():
        return None, "binary sha256 %s does not match TOKENME_RTK_SHA256" % have[:16]
    return path, have


def run_rtk(binary, text, command):
    f = rtk_filter(command)
    if not f:
        return text, "passthrough"
    p = subprocess.run([binary, "pipe", "-f", f], input=text.encode("utf-8", "surrogateescape"),
                       capture_output=True, timeout=60)
    out = p.stdout.decode("utf-8", "surrogateescape")
    if p.returncode != 0 or not out.strip():
        return text, "exit%d->passthrough" % p.returncode
    return out, "ok"


# --------------------------------------------------------------------------
# TokenMe arm (mirrors the P3-5 hook on reachable items)
# --------------------------------------------------------------------------

def run_tokenme(item, text, home, level=None):
    from tokenme import compress as tc
    from tokenme.compress import policy_state
    if item.get("reachable"):
        res = tc.compress(text, item["command"], host_event=hostcaps.SUCCESS_EVENT,
                          host_cap_chars=hostcaps.INLINE_CAP_CHARS,
                          token_counter=policy_state.heuristic_counter, home=home, level=level)
        if res.applied and not policy_state.accept(
                res.raw_tokens, res.out_tokens,
                len(text.encode("utf-8", "surrogateescape")),
                len(res.text.encode("utf-8", "surrogateescape"))):
            return text, "margin"
    else:
        res = tc.compress(text, item["command"], item.get("exit"), home=home, level=level)
    return (res.text, "ok") if res.applied else (text, "passthrough:" + res.reason[:40])


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def score_row(arm, item, raw, out, status, raw_tok=None):
    rt = raw_tok if raw_tok is not None else count(raw)[0]
    ot, method = count(out)
    kept = [f for f in item["facts"] if corpus.fact_ok(f, out)]
    saved = rt - ot
    lossy = len(kept) < len(item["facts"])
    return {"arm": arm, "id": item["id"], "kind": item["kind"],
            "reachable": bool(item.get("reachable")), "raw_tok": rt, "out_tok": ot,
            "saved": saved, "saved_pct": round(100.0 * saved / rt, 2) if rt else 0.0,
            "facts": len(item["facts"]), "facts_kept": len(kept),
            "lost": [f for f in item["facts"] if f not in kept], "lossy": lossy,
            "fact_safe_saved": 0 if lossy else saved, "net_negative": ot > rt,
            "status": status, "method": method, "out_chars": len(out),
            "out_sha256": hashlib.sha256(out.encode("utf-8", "surrogateescape")).hexdigest()}


def score(corpus_dir=corpus.HELDOUT_DIR, arms=ARMS, extra_arms=None):
    """{"rows", "determinism", "rtk", "seal_problems", ...} for one corpus.

    extra_arms: {name: fn(item, text) -> out} (the self-test's empty arm).
    """
    man = corpus.load(corpus_dir)
    rows, det = [], {"runs": DETERMINISM_RUNS, "identical": True, "differing_items": []}
    rtk_bin, rtk_info = rtk_binary() if "rtk" in arms else (None, "not requested")
    homes = [tempfile.mkdtemp(prefix="tokenme-offline-") for _ in range(DETERMINISM_RUNS)]
    try:
        for item in man["items"]:
            text = corpus.item_text(corpus_dir, item)
            raw_tok = count(text)[0]
            tm_out, tm_status = None, None
            if "tokenme" in arms or any(a in arms for a in LENGTH_MATCHED):
                outs = [run_tokenme(item, text, h) for h in homes]
                tm_out, tm_status = outs[0]
                if len({o for o, _ in outs}) != 1:
                    det["identical"] = False
                    det["differing_items"].append(item["id"])
            for arm in arms:
                if arm == "raw":
                    out, st = text, "ok"
                elif arm == "tail-20":
                    out, st = tail(text, 20), "ok"
                elif arm == "head-60":
                    out, st = head(text, 60), "ok"
                elif arm in LENGTH_MATCHED:
                    out, st = length_matched(text, len(tm_out), arm[3:]), "ok"
                elif arm == "rtk":
                    if rtk_bin is None:
                        continue
                    out, st = run_rtk(rtk_bin, text, item["command"])
                elif arm == "tokenme":
                    out, st = tm_out, tm_status
                elif arm == SAFE_ARM:
                    out, st = run_tokenme(item, text, homes[0], level="safe")
                else:
                    raise ValueError("unknown arm %s" % arm)
                rows.append(score_row(arm, item, text, out, st, raw_tok))
            for name, fn in (extra_arms or {}).items():
                rows.append(score_row(name, item, text, fn(item, text), "ok", raw_tok))
    finally:
        for h in homes:
            shutil.rmtree(h, ignore_errors=True)
    seal = corpus.HELDOUT_SEAL if os.path.abspath(corpus_dir) == os.path.abspath(
        corpus.HELDOUT_DIR) else os.path.join(os.path.dirname(corpus_dir),
                                              os.path.basename(corpus_dir) + ".sha256")
    seal_problems = corpus.verify_seal(corpus_dir, seal) if os.path.isfile(seal) else ["no seal"]
    methods = sorted({r["method"] for r in rows})
    return {"corpus": man.get("corpus"), "status": man.get("status"),
            "prereg_seed": man.get("prereg_seed", corpus.PREREG_SEED),
            "items": len(man["items"]), "coverage": corpus.coverage(man),
            "seal_problems": seal_problems, "token_method": methods,
            "rtk": rtk_info if rtk_bin is None else {"sha256": rtk_info},
            "determinism": det, "rows": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--corpus", default=corpus.HELDOUT_DIR)
    ap.add_argument("--name", default="heldout")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--out-dir", default=corpus.RESULTS_DIR)
    args = ap.parse_args(argv)
    res = score(args.corpus, tuple(a for a in args.arms.split(",") if a))
    os.makedirs(args.out_dir, exist_ok=True)
    path = os.path.join(args.out_dir, args.name + ".json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, indent=1)
        f.write("\n")
    print("wrote %s (%d rows, determinism identical=%s, tokens %s)"
          % (path, len(res["rows"]), res["determinism"]["identical"], res["token_method"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
