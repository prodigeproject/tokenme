"""Prepare the vendor directory run.py expects (after the clones and builds).

usage: python benchmark/h2h_claude/prepare_vendor.py VENDOR

Expects, already in VENDOR (see PROTOCOL.md for the pinned commits):
  rtk-target/release/rtk.exe        rtk-ai/rtk, cargo build --release --locked
  squeez-target/release/squeez.exe  claudioemmanuel/squeez, cargo build --release --locked
  ponytail/                         DietrichGebert/ponytail checkout
  token-optimizer/                  alexgreensh/token-optimizer checkout
  caveman/SKILL.md                  caveman's skill text

It then:
  * copies rtk.exe to bin/ and squeez.exe to sqbin/ (separate PATH dirs);
  * copies this repo's tokenme/ package to tokenme_bench/ and forces its
    offline-gate flag to passed (BENCHMARK COPY ONLY: the shipped flag stays
    passed=false, so the shipped compress hook stays off);
  * rewrites token-optimizer's hooks/hooks.json so every hook command first
    exports HOME, USERPROFILE and CLAUDE_CONFIG_DIR from $H2H_SBX_HOME (a
    per-cell sandbox). Its scripts are unchanged; without this its
    SessionStart health step writes the real ~/.claude/settings.json. The
    original file is kept as hooks/hooks.orig.json.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

PREFIX = ('[ -n "$H2H_SBX_HOME" ] && { export HOME="$H2H_SBX_HOME" USERPROFILE="$H2H_SBX_HOME" '
          'CLAUDE_CONFIG_DIR="$H2H_SBX_HOME/.claude"; mkdir -p "$CLAUDE_CONFIG_DIR"; }; ')


def main(vendor):
    for src, dst in (("rtk-target/release/rtk.exe", "bin/rtk.exe"),
                     ("squeez-target/release/squeez.exe", "sqbin/squeez.exe")):
        os.makedirs(os.path.dirname(os.path.join(vendor, dst)), exist_ok=True)
        shutil.copy2(os.path.join(vendor, src), os.path.join(vendor, dst))
    tb = os.path.join(vendor, "tokenme_bench", "tokenme")
    shutil.rmtree(tb, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "tokenme"), tb,
                    ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(tb, "data", "offline_gate.json"), "w", encoding="utf-8") as fh:
        json.dump({"gate": "BENCHMARK COPY ONLY: forced pass so the compress hook runs in "
                           "benchmark/h2h_claude; the repo flag stays passed=false",
                   "passed": True, "reason": "benchmark override", "corpus_sha256": None,
                   "evaluated": None}, fh)
    hj = os.path.join(vendor, "token-optimizer", "hooks", "hooks.json")
    orig = os.path.join(vendor, "token-optimizer", "hooks", "hooks.orig.json")
    if not os.path.exists(orig):
        shutil.copy2(hj, orig)
    data = json.load(open(orig, encoding="utf-8"))
    n = 0
    for entries in data.get("hooks", {}).values():
        for entry in entries:
            for h in entry.get("hooks", []):
                if h.get("type") == "command":
                    h["command"] = PREFIX + h["command"]
                    n += 1
    with open(hj, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2)
    print("token-optimizer: %d hook commands sandboxed" % n)


if __name__ == "__main__":
    main(sys.argv[1])
