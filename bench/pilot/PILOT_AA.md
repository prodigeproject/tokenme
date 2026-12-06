# A/A pilot (P2-7): NOT EXECUTED

No pilot session has run. This file is replaced by
`python bench/pilot/pilot.py measure <claude-code root> <codex root> --out bench/pilot`
once the paid pilot exists.

Plan (`python bench/pilot/pilot.py design --host <host> --model <model> --out bench/pilot`):

- Arms: `normal` and `normal_b` (bench/arms), interleaved in randomized complete
  blocks.
- Tasks: 20 of the 36 dev-pack tasks (`bench/tasks/dev/pack.json`, contaminated,
  exploratory only), seeded stratified pick, k=3. That is 120 sessions per
  host and 240 in total.
- Stamp: EXPLORATORY (no prereg).

Fields the measured report carries per host and model:

| field | value |
|---|---|
| cost per session (USD), mean and SD | not executed |
| per-cell log SD (pooled within-task SD of log cost) | not executed |
| Beta concentration of per-task solve rates | not executed |
| mean solve rate | not executed |
| errored-cell rate | not executed |
| wall time per cell | not executed |
| A/A ratio normal_b/normal with its 99% cluster-bootstrap CI | not executed |
| `bench/ledger.py verify` | not executed |

Validity gate: on each host the 99% CI contains 1.00 and at most 10% of cells
errored. Otherwise the harness is fixed, the pilot is rerun, and no
confirmatory run is scheduled.
