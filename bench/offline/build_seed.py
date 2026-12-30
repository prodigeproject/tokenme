"""Build bench/offline/corpus_heldout from the h2h seed corpus (P3-4).

The seed is the 14-item head-to-head corpus in bench/_cleanroom/h2h/corpus
(left unchanged; its files are referenced by path and sha256, never copied,
because several of them are captures of third-party repositories). Its
facts are the h2h must-survive regexes, unchanged.

It is NOT the confirmatory batch the gate needs: the auditor built it, it
has fewer than 60 items and 40 reachable ones, some items share source
repos with the dev corpus, and the prototype was tuned with it in view. The
manifest says so (status SEED), corpus.coverage() fails on it, and
summarize.py reports the gate as not evaluable. The independent author's
batch replaces it under the same layout.

  python bench/offline/build_seed.py          # write manifest + seal
  python bench/offline/build_seed.py --check  # exit 1 when out of date

Dev tooling (Python 3.10+).
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.append(HERE)

import corpus  # noqa: E402

H2H = os.path.join(corpus.BENCH, "_cleanroom", "h2h", "corpus")
SOURCES = {
    "pytest_fail_verbose": "h2h-fixture:pyproj", "pytest_fail_default": "h2h-fixture:pyproj",
    "pytest_fail_masked": "h2h-fixture:pyproj", "cargo_test_pass": "tokenme:bench_inputs",
    "git_log_stat": "rtk", "git_diff_rtk": "rtk", "git_status": "h2h-fixture:dirtyrepo",
    "rg_search": "rtk", "ls_listing": "rtk", "python_traceback": "h2h-fixture:crash",
    "service_log": "h2h-synthetic:service_log", "read_runner_rs": "rtk",
    "git_diff_ts": "tokenme:bench_inputs", "verbose_prose": "tokenme:bench_inputs",
}
STATUS = ("SEED (h2h, auditor-built). Not independent, not sealed before compressor "
          "work, fewer than 60 items / 40 reachable, and it shares sources with the dev "
          "corpus: it exercises the tooling and never counts as confirmation.")


def build():
    with open(os.path.join(H2H, "manifest.json"), encoding="utf-8") as f:
        seed = json.load(f)
    items = []
    for m in seed:
        path = os.path.join(H2H, m["id"] + ".txt")
        if not os.path.isfile(path):
            continue                    # pip_list_json: listed, never shipped
        rel = os.path.relpath(path, corpus.HELDOUT_DIR).replace(os.sep, "/")
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", "surrogateescape")
        item = {"id": m["id"], "file": rel, "sha256": corpus.sha256_file(path),
                "command": m["command"], "kind": m["kind"],
                "tool": "prose" if m["kind"] == "prose" else "Bash", "shell": "bash",
                "exit": int(m.get("exit", 0)), "source_repo": SOURCES.get(m["id"], "unknown"),
                "facts": list(m["facts"])}
        item.update(corpus.labels(item, text))
        items.append(item)
    return {"corpus": "heldout-seed-h2h", "status": STATUS, "author_role": "auditor",
            "prereg_seed": corpus.PREREG_SEED, "source": "bench/_cleanroom/h2h/corpus",
            "items": items}


def dump(man):
    return json.dumps(man, indent=1, ensure_ascii=False) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    man = build()
    path = os.path.join(corpus.HELDOUT_DIR, "manifest.json")
    if args.check:
        cur = open(path, encoding="utf-8").read() if os.path.isfile(path) else ""
        probs = corpus.verify_seal() if os.path.isfile(corpus.HELDOUT_SEAL) else ["no seal"]
        if cur != dump(man) or probs:
            print("corpus_heldout is out of date: %s" % (probs or "manifest differs"))
            return 1
        print("corpus_heldout up to date (%d items)" % len(man["items"]))
        return 0
    os.makedirs(corpus.HELDOUT_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dump(man))
    corpus.write_seal(header=(
        "P3-4 held-out corpus seal: sha256 of manifest.json (which holds the facts)",
        "and every item file. Written by bench/offline/build_seed.py.",
        "STATUS: SEED (h2h, auditor-built); not a confirmatory batch."))
    cov = corpus.coverage(man)
    print("wrote %d items (%d reachable); confirmatory coverage ok=%s"
          % (cov["items"], cov["reachable"], cov["ok"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
