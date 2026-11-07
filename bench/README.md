# bench/: benchmark harness (dev only, not shipped)

Python 3.10+ dev tooling. Nothing in the `tokenme` runtime package imports
it, and it makes no network calls of its own. Only `runner.py --agent real`
starts a host CLI, and that CLI calls the model API and costs money.

| file | what it does |
|---|---|
| `charter.json` | the programme charter (P0-9): roles, budget caps, cut order |
| `prereg.py`, `prereg.schema.json` | write and check a pre-registration (P2-1); `freeze` writes both hosts' confirmatory preregs from `prereg/c1.json` and refuses a dirty tree, PENDING values, a missing `v0.5.0-rc1` tag or a seal touched by more than one commit; `timeline` checks the prereg commit came before the run (P4-1) |
| `ledger.py` | the hash-chained `attempts.jsonl` / `events.jsonl`, write-once files and the result-root lock |
| `runner.py` | runs randomized complete blocks on Claude Code or Codex, with the mock agent or the real CLI |
| `hosts/` | per-host isolation, command line, usage ledger and pricing; `hosts/mock.py` is the MOCK agent |
| `stats.py` | exact Wilcoxon, sign test, Holm, TOST, trimmed mean, geometric-mean ratio and cluster bootstrap (P2-5) |
| `analyze.py` | the pre-registered analysis of one result root, written to `report.json` |
| `power.py` | MDE, NI power, the A/A, coverage and Holm-null simulations, and the sizing rule |
| `report.py` | `REPORT.md` from `report.json`, with the wording rules and README refusals; `--gates` applies the P4-2 decision rules to the confirmatory reports, `--sync [--check]` generates the defaults module, plugin `hooks.json` and the README/CLAIMS blocks from `results/c1/gates.json` (P4-3) |
| `lint_overlap.py` | the router overlap lint (P1-6); also scans the task packs' prompts |
| `tasks/` | task packs (P2-2): schema, the contaminated dev pack D, the EXAMPLE pack, pack C's seal manifest, the public-draw stub; see `tasks/README.md` |
| `score/` | deterministic scoring (P2-3): `score.py` (hidden tests, returned message, fixture integrity, diff hygiene, SWE-bench grader stub), `prose.py`, `selftest.py` |
| `workspaces/` | nothing stored: each cell's workspace is built from its own task |
| `arms/` | the arms as data (P2-4): `*.toml` (schema in `schema.json`, rules in `armlib.py`), activation probes and gates (`activation.py`), vendor install recipes (`install.py`; plan only outside the container) |
| `container/Dockerfile` | the disposable Linux container every competitor arm runs in (not built yet) |
| `replay.py`, `REPLAY_CEILING.md` | the zero-cost replay ceiling of tool-output compression over recorded sessions, and its generated report (P2-6) |
| `pilot/` | the A/A pilot planner and measurement (`pilot.py`, P2-7); `power.py --from-pilot` locks n, k and the budget |
| `prereg/PREREG-C1.draft.md`, `prereg/c1.json` | the confirmatory prereg draft and the P4-1 freeze design for both hosts, PENDING the pilot, pack C and tag `v0.5.0-rc1` |
| `quality/` | the quality-guard decision (P2-8): labelled dev diffs, the held-out seal, `compare.py` (bandit, ruff S rules, semgrep OSS when installed), `decide.py` and `evaluate.py` with `RESULTS.md` (P3-8 gate, dev scores); see `quality/README.md` |
| `offline/` | the offline held-out gate for hook compression (P3-4): corpus labels and seal, `score.py` (raw, naive, length-matched, rtk and TokenMe arms), `summarize.py` (metrics and the pre-declared gate; `--write-flag`); see `offline/README.md` |
| `select.py` (logic in `selection.py`), `DECISIONS.md`, `results/dev/` | P3-9 dev candidate selection: EXPLORATORY dev designs on pack D, the pre-declared rule, the dev selection log that `select.py check-log` checks against every dev attempt, and the freeze of the advanced candidates into the PREREG draft (tag `v0.5.0-rc1`); no dev run yet |
| `replicate.py`, `replicate.sh`, `replicate.ps1`, `REPLICATIONS.md`, `reviews/CHECKLIST.md` | the replication kit (P4-4): `publish` writes the redacted confirmatory data to `results/c1/`, `--analysis-only` regenerates every published `report.json` and `gates.json` and compares sha256, `--live` re-runs with your own keys (paid), `check-log` checks the SA's entry in `REPLICATIONS.md`; the external review checklist. Nothing published yet |
| `continuity/rereads.py` | redundant post-compaction re-reads in a transcript, the exploratory P3-7 metric (cc_normal vs cc_continuity; not run yet) |
| `_cleanroom/` | the frozen clean-room prototype; do not edit it |

`benchmark/provider_total/run.py` is superseded. It no longer launches
sessions, and only `--summary-only` and `--dry-run` still work on the old
result roots.

## A run, end to end

```sh
# 1. design -> prereg (write-once), then commit it before any session
python bench/prereg.py write --design my_design.json --out bench/prereg/cc-confirm-1 --probe-binary
git add bench/prereg/cc-confirm-1 && git commit -m "prereg cc-confirm-1"

# 2. mock dry run: the full pipeline, no process spawned and no cost
python bench/runner.py --prereg bench/prereg/cc-confirm-1/prereg.json \
    --result-root bench/results/dry --agent mock --mock-log-sd 0.23

# 3. the real run (paid). It refuses on a dirty tree, a changed prereg, a
#    prereg commit that is not an ancestor of HEAD, or a missing charter.
TOKENME_BENCH_ALLOW_SPEND=1 python bench/runner.py --confirmatory --agent real \
    --prereg bench/prereg/cc-confirm-1/prereg.json --binary /path/to/claude

# 4. verify, analyze and report
python bench/ledger.py verify bench/results/cc-confirm-1
python bench/analyze.py bench/results/cc-confirm-1
python bench/report.py bench/results/cc-confirm-1/report.json
```

## The confirmatory run C1 (P4-1, P4-2, P4-3, P4-4)

Not executed. Everything below needs the A/A pilot (P2-7), the sealed pack C
from the independent author, a signed charter, tag `v0.5.0-rc1` with the P3-9
freeze block filled in, the container image, both host CLIs and the owner's
budget sign-off. Planned load is about 1,900-2,800 paid sessions.

```sh
# P4-1: fill every PENDING in bench/prereg/c1.json, then on a clean tree
python bench/prereg.py freeze --design bench/prereg/c1.json --check-only
python bench/prereg.py freeze --design bench/prereg/c1.json --probe-binary
git add bench/prereg/PREREG-C1.md bench/prereg/c1 && git commit -m "prereg c1"
# only now unseal pack C; wiring check (1 dev task, 100% activation, both hosts)
python bench/runner.py --prereg bench/prereg/c1/c1-cc/prereg.json --wiring --agent real     --result-root bench/results/wiring-cc
# P4-2 (paid): one root per prereg; repeat for c1-cx, c1-cc-desc, c1-cx-desc
TOKENME_BENCH_ALLOW_SPEND=1 python bench/runner.py --confirmatory --agent real     --prereg bench/prereg/c1/c1-cc/prereg.json --result-root bench/results/c1-raw/c1-cc
python bench/ledger.py verify bench/results/c1-raw/c1-cc
python bench/prereg.py timeline bench/results/c1-raw/c1-cc
python bench/analyze.py bench/results/c1-raw/c1-cc
# P4-4: publish the redacted copy (raw roots stay local); it must self-replicate
python bench/replicate.py publish bench/results/c1-raw/c1-cc bench/results/c1-raw/c1-cx     bench/results/c1-raw/c1-cc-desc bench/results/c1-raw/c1-cx-desc --out bench/results/c1
# P4-3: gates from the published reports, then the generated defaults and docs
python bench/report.py --gates bench/results/c1/gates.json     --report bench/results/c1/c1-cc/report.json --prereg bench/prereg/c1/c1-cc/prereg.json     --report bench/results/c1/c1-cx/report.json --prereg bench/prereg/c1/c1-cx/prereg.json
python bench/report.py --sync
# P4-4: the second analyst, from a clean checkout, then appends the printed entry
sh bench/replicate.sh --analysis-only --replicator NAME --role SA --independence full
python bench/replicate.py check-log
```

A design file has `run_id`, `mode`, `host {name, model, effort, binary}`,
`pack` (a JSON pack `{suite, tasks: [{id, ticket, stratum, files}],
template?, scorer?}`), `arms` (`{id, family, injection, neutral?}`;
families are `control`, `aa`, `decision`, `neutral` and `descriptive`;
injections are `none`, `policy` with a `C1`..`N3` id, `text` with a path,
and `plugin_dir`), plus optional `design {k, seed, workers, bootstrap_B}`,
`competitors`, `budget` and `rules`. Without `--prereg` a run is stamped
EXPLORATORY, and `report.py --readme` refuses it.

## Rules the code enforces

- **Ledger.** Each attempt is one line of `attempts.jsonl`. A line holds its
  own sha256 and the previous line's, and `ledger.py verify` names the first
  broken line. Attempt directories and their files are never overwritten.
- **Retries.** A retry happens only for an infrastructure failure before
  the first API call (no request in the usage ledger). It is recorded as
  attempt n+1, up to `rules.max_retries`. Timeouts and agent errors are
  terminal.
- **Budget.** Cost comes from each attempt's P1-4 ledger
  (`tokenme.provider` + `tokenme.pricing`). Before each block the runner
  projects the spend plus the block size times the largest cell cost so far.
  If that would pass the lowest of `--budget-usd`, the prereg cap and the
  charter's per-host cap, the runner records `budget_stop` and exits 0
  after the last complete block. `--resume` continues the same run id later.
- **Analysis.** ITT is primary and per-protocol secondary. The decision,
  attribution and descriptive families each get their own Holm correction.
  A/A is valid only if the 99% CI of normal_b/normal contains 1.00.
  Quality is non-inferior only if the one-sided 95% lower bound is above
  -7.5 pp. Cost per solved task is a ratio of sums with a CI, and gets no
  test.
- **Scoring.** On a scored pack a real cell is solved only if every gate in
  `score/score.py` passes, on the message the session returned (not
  FINAL_RESPONSE.md). `--agent real` refuses unless `score/selftest.py`
  passes on every task. A sealed pack must match its committed manifest,
  have a signed IA attestation from someone other than the maintainer and
  pass the overlap lint, or no run on it starts.
- **Wording.** `report.py` says a cost went down only when the CI is below
  1.00, Holm p < 0.05 and non-inferiority holds. Otherwise it says "no
  detectable difference (MDE x%)".

## Validation (tests/bench/)

`stats.py` reproduces the audit's runs_v4_luna_2 numbers from the
committed census (Wilcoxon, sign test, and the seed-12345 bootstrap CI).
`power.py` reproduces the plan's NI power and MDE table. The simulations
check CI coverage, the Holm null rate and the A/A false-invalidation rate.
Run `python bench/power.py validate` to print them.
