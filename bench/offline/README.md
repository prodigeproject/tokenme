# Offline held-out gate for tool-output compression (P3-4)

This directory decides whether the P3-5 PostToolUse(Bash) compression hook
may be exposed at all. The gate is offline and deterministic, and it costs
nothing to run.

| file | what it does |
|---|---|
| `corpus.py` | loads a corpus and labels each item with its host event, masked exit and reachability (P1-1 rules, through `bench/replay.classify`); writes and verifies the sha256 seal; `coverage()` checks the confirmatory-batch requirements; `facts_commit_order()` checks in git that the facts were committed before any scoring output |
| `corpus_heldout/manifest.json` | the corpus: one entry per item with the command, kind, tool, shell, exit, host_event, chars, reachable flag, source repo and must-survive facts |
| `corpus_heldout.sha256` | the seal over `manifest.json` (which holds the facts) and every item file |
| `build_seed.py` | builds the current corpus from the h2h seed (`--check` exits 1 when it is stale) |
| `capture.py` | drafts the confirmatory batch for the independent author: `run PLAN.tsv OUT` runs each command (bash or PowerShell) and writes items plus a manifest with **empty** facts and `author_role: "IA-draft"`; `check OUT` prints the coverage and the items still without facts. It never writes facts, the IA role or the seal |
| `AUTHOR_BRIEF.md` | a standalone brief for the independent author: who qualifies, what to deliver, and the steps from capture to sealed commit |
| `score.py` | port of the h2h `score.py`: runs the arms `raw`, `tail-20`, `head-60`, the length-matched `lm-head` / `lm-tail` / `lm-headtail`, `rtk` (a pinned external binary through `TOKENME_RTK_BIN` and `TOKENME_RTK_SHA256`; skipped otherwise) and `tokenme` (run 3 times, which must give identical bytes) |
| `summarize.py` | port of the h2h `summarize.py`, plus the pre-declared gate. `--write-flag` writes the runtime build flag `tokenme/data/offline_gate.json` |
| `results/` | scoring outputs. `seed_h2h.*` is the seed run |

The summary reports these metrics for the reachable items and for all
items, separately:

- fact recall and lossy items;
- the saving and the fact-safe saving;
- net-negative items;
- the per-kind median, for every kind with at least 3 items;
- the totals without the largest item.

## The corpus today: a seed, not a confirmatory batch

`corpus_heldout/` currently holds the 14-item h2h head-to-head corpus. Its
files stay in `bench/_cleanroom/h2h/corpus` and are referenced by path and
sha256. They are not copied, because several are captures of third-party
repositories. It fails the confirmatory requirements:

- it has 7 reachable items;
- it uses 5 sources;
- it has no PowerShell item;
- the auditor wrote it, not the independent author;
- the prototype's thresholds were tuned with it in view.

The gate on it is therefore `not_evaluable`, and the build flag stays
`passed: false`. The seed numbers in `results/seed_h2h.md` are exploratory
and in-sample.

## Delivering the confirmatory batch (independent author)

1. Capture at least 60 items, at least 40 of them host-reachable. They must
   come from at least 8 repositories that are disjoint from the dev and
   h2h sources, and cover at least 8 kinds, including Windows
   PowerShell-hosted runs (`"shell": "powershell"`) and masked exits.
2. Write the facts into `manifest.json` (failing ids, assertion values,
   panic locations, file:line, counts, commit hashes and subjects, changed
   paths), set `"author_role": "IA"`, label each item with `corpus.labels()`,
   write the seal with `corpus.write_seal()` and **commit both before any
   compressor runs**. `test_facts_before_compressor` checks that order in
   git.
3. Run `python bench/offline/score.py`, then `python
   bench/offline/summarize.py results/heldout.json --md results/heldout.md
   --write-flag`. Commit the results and the flag.

A fix made after unsealing needs a fresh sealed batch of at least 15 items.
Opened items never count as confirmation again.

Dev tooling, Python 3.10+. The runtime package never imports it.
