"""Capture helper for the confirmatory held-out batch (P3-4).

The P3-4 gate is `not_evaluable` until an independent author (IA) delivers
a sealed batch (bench/offline/README.md). This script does the mechanical
part of that job and nothing else:

  python bench/offline/capture.py run PLAN.tsv OUT_DIR
      Runs every command of PLAN.tsv and writes OUT_DIR/items/<id>.txt and
      OUT_DIR/manifest.json: one draft entry per item with its command,
      kind, shell, exit code, source repo, P1-1 labels and sha256, and an
      EMPTY facts list. author_role is "IA-draft".

  python bench/offline/capture.py check OUT_DIR
      Prints the coverage (corpus.coverage) and every item still without
      facts. Exits 1 while anything is missing.

PLAN.tsv, one command per line (# comments allowed):

  id <TAB> source_repo <TAB> cwd <TAB> shell <TAB> kind <TAB> command

shell is `bash` or `powershell`. The output the model would see is stdout
and stderr merged, as Claude Code's Bash tool returns them.

What this script never does, by design:

* write facts: the IA writes them by hand, before any compressor runs on
  the batch, so the facts cannot be tuned to TokenMe's output;
* set author_role to "IA", write the seal or commit: the IA does that
  (corpus.write_seal), and test_facts_before_compressor checks the order;
* run TokenMe on the captures.

Dev tooling, Python 3.10+. The runtime package never imports it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.append(HERE)

import corpus  # noqa: E402

SHELLS = ("bash", "powershell")
TIMEOUT_S = 600


def read_plan(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 6:
                raise ValueError("%s:%d: want 6 tab-separated fields, got %d" % (path, n, len(parts)))
            iid, repo, cwd, shell, kind, command = (p.strip() for p in parts)
            if shell not in SHELLS:
                raise ValueError("%s:%d: shell must be bash or powershell" % (path, n))
            if not iid.replace("_", "").replace("-", "").isalnum():
                raise ValueError("%s:%d: id must be [A-Za-z0-9_-]" % (path, n))
            rows.append({"id": iid, "source_repo": repo, "cwd": cwd, "shell": shell,
                         "kind": kind, "command": command})
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate ids in %s" % path)
    return rows


def shell_argv(shell, command):
    if shell == "bash":
        exe = shutil.which("bash")
        if not exe:
            raise RuntimeError("bash not found")
        return [exe, "-c", command]
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        raise RuntimeError("powershell not found")
    return [exe, "-NoProfile", "-NonInteractive", "-Command", command]


def capture(row, runner=subprocess.run):
    proc = runner(shell_argv(row["shell"], row["command"]), cwd=row["cwd"],
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TIMEOUT_S)
    return proc.stdout, proc.returncode


def run(plan, out_dir, runner=subprocess.run):
    rows = read_plan(plan)
    items_dir = os.path.join(out_dir, "items")
    os.makedirs(items_dir, exist_ok=True)
    items = []
    for row in rows:
        data, code = capture(row, runner)
        rel = "items/%s.txt" % row["id"]
        with open(os.path.join(out_dir, rel), "wb") as f:
            f.write(data)
        item = {"id": row["id"], "file": rel, "sha256": hashlib.sha256(data).hexdigest(),
                "command": row["command"], "kind": row["kind"], "tool": "Bash",
                "shell": row["shell"], "exit": code, "source_repo": row["source_repo"],
                "facts": []}
        item.update(corpus.labels(item, data.decode("utf-8", "surrogateescape")))
        items.append(item)
        print("%-32s exit=%-3s chars=%-7d reachable=%s" % (
            row["id"], code, item["chars"], item["reachable"]))
    manifest = {"corpus": "heldout-confirmatory-draft", "author_role": "IA-draft",
                "status": "DRAFT: facts not written, not sealed. The IA writes the facts, "
                          "sets author_role to IA, seals and commits before any compressor "
                          "runs (bench/offline/README.md).",
                "prereg_seed": corpus.PREREG_SEED, "items": items}
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1)
        f.write("\n")
    return manifest


def check(out_dir):
    man = corpus.load(out_dir)
    cov = corpus.coverage(man)
    missing = [i["id"] for i in man["items"] if not i.get("facts")]
    for k, ok in cov["checks"].items():
        print("%-22s %s" % (k, "ok" if ok else "MISSING"))
    if missing:
        print("items without facts (%d): %s" % (len(missing), ", ".join(missing[:20])))
    return 0 if cov["ok"] and not missing else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("plan")
    r.add_argument("out_dir")
    c = sub.add_parser("check")
    c.add_argument("out_dir")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        run(args.plan, args.out_dir)
        return 0
    return check(args.out_dir)


if __name__ == "__main__":
    sys.exit(main())
