# Replications of the confirmatory results (P4-4)

Status: **no replication yet.** The confirmatory run C1 (P4-2) has not been
executed, so `bench/results/c1/` holds no published root and there is
nothing to replicate. This file is the log the replications go into.

## What is published

After P4-2 the maintainer runs `sh bench/replicate.sh --publish RAW_ROOT...`
(`bench/replicate.py publish`). For every confirmatory root it writes
`bench/results/c1/<root>/`:

| file | what it is |
|---|---|
| `attempts.jsonl`, `events.jsonl` | the hash-chained ledgers, redacted by `benchmark/redact.py`; re-chained only where redaction changed a line |
| `run-<id>.json` | the run manifest (schedule, arms, seed, prereg sha256 and its repo-relative path) |
| `report.json` | the maintainer's `bench/analyze.py` output, byte for byte |
| `cells/<cell>/attempt-<n>/prompt.md`, `result.json`, `delivered.json` | the prompt each session got, its scored record and the files delivered into the workspace |
| `REDACTION.json` | what was replaced, and for every re-chained ledger the original and new line hashes |

Workspaces, host transcripts and stderr logs stay private: they hold the
machine's paths and command output. The analysis scripts are the committed
`bench/analyze.py`, `bench/stats.py`, `bench/ledger.py` and `bench/report.py`;
the preregs are under `bench/prereg/c1/`. `bench/results/c1/gates.json` is the
P4-3 gate file computed from the published reports.

## How to replicate

Analysis only (no keys, no cost, minutes):

```sh
git clone <repo> && cd tokenme
sh bench/replicate.sh --analysis-only --replicator "Your Name" --role SA --independence full
```

```powershell
$env:PYTHON = 'C:\path\to\python.exe'   # optional; Python 3.10+
.\bench\replicate.ps1 --analysis-only --replicator "Your Name" --role SA --independence full
```

The kit verifies every ledger chain, scans the published tree for absolute
user paths, e-mail addresses and API-key shapes, re-runs the pre-registered
analysis on the redacted data and compares the sha256 of each regenerated
`report.json` (and of `gates.json`) with the published file. It ends with an
entry to append below.

Live (paid, with your own API keys; encouraged, not required):

```sh
TOKENME_BENCH_ALLOW_SPEND=1 sh bench/replicate.sh --live \
    --prereg bench/prereg/c1/c1-cc/prereg.json --binary /path/to/claude \
    --result-root bench/results/replication-cc
```

A live run is a new sample. Compare its effects and confidence intervals with
the published report; its hashes will differ.

## Rules for entries

- Append only. Never edit or delete an entry, including your own; a
  correction is a new entry that names the one it corrects.
- `role: SA` entries come from the charter's second analyst
  (`bench/charter.json` `second_analyst.name`), who must not be the
  maintainer. If the charter's `independence_fallback.in_use` is true, the
  entry says `independence: reduced`; otherwise `full`.
- `role: external` entries are welcome from anyone. They do not replace the
  SA entry.
- `result: match` needs every published report (and `gates.json`, when
  published) recorded with equal published and regenerated sha256.
- A mismatch or a leak is recorded too, as `result: FAILED`, and opened as an issue.
  It blocks every confirmatory claim until resolved.

`python bench/replicate.py check-log` checks this file: exit 0 once a valid
SA entry matches every published report, 1 when an SA entry is invalid (for
example by the maintainer, or with a stale sha256), 2 while not evaluable.

## Entries

<!-- entries BEGIN -->
<!-- entries END -->

## External review

The protocol and arm configurations are open to outside review: competitor
maintainers and independent benchmark authors are invited to check them
against [`bench/reviews/CHECKLIST.md`](reviews/CHECKLIST.md). Each reviewer's
notes are published unedited as `bench/reviews/<date>-<reviewer>.md`, with
the maintainer's response, if any, in a separate file next to it.

| date invited | reviewer | affiliation | scope | status | notes |
|---|---|---|---|---|---|
| | | | | none invited yet | |
