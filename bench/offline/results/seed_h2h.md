# Offline held-out gate (P3-4): heldout-seed-h2h

Status: SEED (h2h, auditor-built). Not independent, not sealed before compressor work, fewer than 60 items / 40 reachable, and it shares sources with the dev corpus: it exercises the tooling and never counts as confirmation.

## Gate (host-reachable subset)

Verdict: **not_evaluable** (n = 7).

- not evaluable: corpus is not a confirmatory batch (items>=60, reachable>=40, repos>=8, has_powershell, independent_author)

- a_recall_100_and_0_lossy: met
- a_rule_of_three_bound: NOT met
- b_0_net_negative: met
- c_saving_ge_15pct: met
- c_bootstrap_lower_ge_8pct: met
- c_excl_largest_ge_10pct: met
- d_beats_best_control_p_lt_0_05: NOT met

Fact-safe saving 34.41% (bootstrap lower 19.36%, without rg_search 33.69%); best length-matched control lm-headtail.

## Arms: reachable items

| arm | items | saved | recall | lossy | fact-safe saved | net-neg | median item | fact-safe w/o largest |
|---|---|---|---|---|---|---|---|---|
| raw | 7 | 0.0% | 100.0% | 0 | 0.0% | 0 | 0.0% | 0.0% |
| tail-20 | 7 | 85.36% | 41.94% | 6 | 13.44% | 0 | 81.44% | 19.37% |
| head-60 | 7 | 54.8% | 61.29% | 4 | 7.41% | 0 | 36.59% | 10.68% |
| lm-head | 7 | 36.84% | 61.29% | 4 | 0.0% | 0 | 33.51% | 0.0% |
| lm-tail | 7 | 37.55% | 74.19% | 3 | 11.68% | 0 | 31.94% | 16.84% |
| lm-headtail | 7 | 35.97% | 93.55% | 2 | 20.65% | 0 | 32.03% | 15.63% |
| tokenme | 7 | 34.41% | 100.0% | 0 | 34.41% | 0 | 34.11% | 33.69% |

Per-kind median saving (kinds with at least 3 items):

- raw: vcs 0.0%
- tail-20: vcs 81.44%
- head-60: vcs 53.15%
- lm-head: vcs 0.0%
- lm-tail: vcs 0.0%
- lm-headtail: vcs 0.0%
- tokenme: vcs 0.0%

## Arms: all items

| arm | items | saved | recall | lossy | fact-safe saved | net-neg | median item | fact-safe w/o largest |
|---|---|---|---|---|---|---|---|---|
| raw | 13 | 0.0% | 100.0% | 0 | 0.0% | 0 | 0.0% | 0.0% |
| tail-20 | 13 | 94.2% | 45.16% | 9 | 5.56% | 0 | 87.17% | 8.27% |
| head-60 | 13 | 83.81% | 56.45% | 7 | 13.23% | 0 | 36.59% | 19.68% |
| lm-head | 13 | 9.61% | 67.74% | 6 | 0.0% | 0 | 0.0% | 0.0% |
| lm-tail | 13 | 10.02% | 87.1% | 3 | 4.97% | 0 | 0.0% | 7.4% |
| lm-headtail | 13 | 9.54% | 93.55% | 4 | 4.03% | 0 | 0.0% | 6.0% |
| tokenme | 13 | 9.33% | 100.0% | 0 | 9.33% | 0 | 0.0% | 13.89% |

Per-kind median saving (kinds with at least 3 items):

- raw: test 0.0%, vcs 0.0%
- tail-20: test 79.94%, vcs 87.97%
- head-60: test 23.02%, vcs 67.11%
- lm-head: test 67.34%, vcs 0.0%
- lm-tail: test 74.17%, vcs 0.0%
- lm-headtail: test 66.8%, vcs 0.0%
- tokenme: test 67.8%, vcs 0.0%
