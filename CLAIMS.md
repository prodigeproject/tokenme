# Claims ledger

This file lists every public claim the 2026-11-03 audit checked (23 claims,
repository HEAD `8de6180`), what the raw data says, and what the docs say now.
It supersedes the benchmark wording in earlier README versions and in any post
that quoted them.

- **Verdict** is one of `reproduced` (the number stands as published),
  `restated` (the docs now carry the recomputed value or the missing context)
  or `withdrawn` (the claim is no longer made). The audit's own verdict is shown
  next to it.
- **Source run dir** is relative to the repository root. Most raw runs are
  gitignored and exist only on the maintainer's machine; those rows say
  "owner-machine only". Every recomputed value is also stored in
  [`benchmark/evidence/claims_audit.json`](benchmark/evidence/claims_audit.json)
  under `claims.<ID>`, and the per-arm totals under `runs.<run dir>`.
- **Policy sha256** identifies the TokenMe policy text that ran: the sha256 of
  the lines `<case>:<skill_sha256>` (cases sorted) taken from each TokenMe cell's
  `route.json`. `n/a` means the claim is not about a TokenMe policy.
- Unless a row says otherwise, every benchmark number here is exploratory and
  in-sample: n=10 cases (n=5 for the provider pilot), k=1 session per cell, on
  the tickets the policy was tuned on.

| ID | Claim | Location | Verdict | Recomputed value | CI or test | Source run dir | Policy sha256 |
|---|---|---|---|---|---|---|---|
| C01 | 30-cell paired table: Normal 784,541 total, TokenMe 660,517 total (all columns) | README.md (old 'Latest live benchmark'); COMPACT_POLICY_REPORT.md provider table | **reproduced** (audit: verified) | Every field matches the raw JSONL. The arm on disk is tokenme_v4, published as 'v3 Compact Policy'. | exact recount of turn.completed usage | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C02 | TokenMe used 15.81% fewer total, 15.89% fewer input, 11.09% fewer output tokens, 12.08% lower cost | README.md (old headline); COMPACT_POLICY_REPORT.md deltas | **restated** (audit: verified-but-misleading) | Arithmetic exact, but n=10, k=1, in-sample (policy tuned on these tickets). Total 95% CI [-33.1%, +0.4%], not significant. 43% of the saving is one outlier baseline cell; without it -10.55%; against pooled Normal medians -10.17%. Two same-day variants not published: +7.82% and -16.92%. | bootstrap CI [-33.1%, +0.4%]; sign test p=0.754; Wilcoxon exact p=0.131 | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C03 | Reasoning increased by 30.5%; absolute cache-read was lower | README.md (old headline); COMPACT_POLICY_REPORT.md | **reproduced** (audit: verified) | 2,392 vs 1,833 reasoning (+30.50%); cached input 523,008 vs 631,040. | exact recount | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C04 | Every listed arm passed 10/10 deterministic fixture checks | README.md (old); COMPACT_POLICY_REPORT.md; LATEST_6_ARM_REPORT.md | **restated** (audit: verified-but-misleading) | True, but the scorer is at its ceiling (418 of 420 cells pass across 42 arm-batches) and reads FINAL_RESPONSE.md, not the returned message. It cannot tell arms apart. | score.json recount | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | n/a (scorer claim) |
| C05 | Previous 60-cell reference: Caveman 876,701, Ponytail 845,959, RTK 1,195,620 | README.md (old table); LATEST_6_ARM_REPORT.md | **restated** (audit: verified-but-misleading) | Exact, but the README showed 4 of 6 arms under another batch's Normal. The same batch's TokenMe v2 (+19.70%) and v3 (+13.64%) rows were omitted; v3 lost to Ponytail. The competitor table is removed from the README. | exact recount | `benchmark/audit_10_case/runs_latest_six_v3` (owner-machine only) | v2 4869d00afee4fb9f40117b3e684b656cbf89533843b4fc9fd4a50913a7fe7036; v3 f3558bb3d8a865ffb0013b352a74b94c44dc975d907d36aeeadca287328b175c |
| C06 | Caveman, Ponytail and RTK were 15.12%, 11.08% and 57.00% above Normal | README.md (old); LATEST_6_ARM_REPORT.md | **withdrawn** (audit: overstated) | Single-batch figures; the same injected text over other batches gave Caveman mean +7.3% (6 batches), Ponytail +8.4% (4), RTK +52.0% (4). Arms were prompt-text imitations, not the shipped products, and RTK filtering never engaged. Withdrawn as a competitor comparison. | per-case bootstrap CI Caveman [-5.0%, +42.9%], Ponytail [-3.7%, +32.7%] | `benchmark/audit_10_case/runs_latest_six_v3` (owner-machine only) | n/a (competitor text) |
| C07 | Compact policy reduced completed commands 30 to 20 and command-output chars 55,762 to 49,378 | README.md (old); COMPACT_POLICY_REPORT.md | **reproduced** (audit: verified) | Commands 30 to 20; chars 55,762 to 49,378; the largest single command grew 9,849 to 16,521. | count of item.completed command_execution events | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C08 | Estimated cost = uncached x $0.20/MTok + cached x $0.02/MTok + output x $1.20/MTok | README.md; COMPACT_POLICY_REPORT.md | **restated** (audit: unverifiable) | The formula reproduces every published dollar value; the price sheet is not in the repo and sessions ran on a local Codex login, so it is labelled an estimate, never a bill. | arithmetic check | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | n/a |
| C09 | The 30-cell run pairs Normal and the Compact Policy; 'two compatible Luna runs' | README.md (old); COMPACT_POLICY_REPORT.md | **restated** (audit: verified-but-misleading) | 30 cells = 3 arms. The third arm, tokenme_v3_before, was 801,199 (+2.12% vs Normal). The run was two invocations; the batches differ in cache state (81.79% vs 87.84%). | manifest and timestamps | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | v3_before f3558bb3d8a865ffb0013b352a74b94c44dc975d907d36aeeadca287328b175c |
| C10 | Paired mean delta -12,402; bootstrap 95% [-25,609, +465] | COMPACT_POLICY_REPORT.md | **reproduced** (audit: verified) | Mean -12,402.4; repo bootstrap (seed 17) [-25,608.7, +464.6]; audit bootstrap (seed 12345) [-25,501, +320]. The interval includes 0. | run.py _bootstrap_ci re-executed | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C11 | Lower on six cases, tied on rtk_errors, higher on pony_dedupe, rtk_redact, rtk_routes | COMPACT_POLICY_REPORT.md | **reproduced** (audit: verified) | 6 lower; rtk_errors +0.01%; pony_dedupe +0.25%; rtk_redact +12.05%; rtk_routes +22.51%. The tool-heavy stratum got worse (+11.7%). | per-case recount | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C12 | Method: arms baseline/tokenme_v3_before/tokenme_v3_compact; reproduce with run_compact.py --result-root runs_compact_public | COMPACT_POLICY_REPORT.md; README.md Reproduce | **restated** (audit: verified-but-misleading) | Produced by run_v4.py (commit 913a39c, later renamed run_v3_compact.py then run_compact.py), arm tokenme_v4, result root runs_v4_luna_2. | git history | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C13 | Decision: keep the Compact Policy; it achieved lower input/output/trajectory/cost while preserving quality | COMPACT_POLICY_REPORT.md | **withdrawn** (audit: overstated) | Not significant (sign p=0.754, Wilcoxon p=0.131, permutation p=0.094). The quality gate cannot discriminate, and the prose saving came partly from forbidding the agent's word-count self-check. | sign, Wilcoxon, permutation tests | `benchmark/audit_10_case/runs_v4_luna_2` (owner-machine only) | `de80290714912296fa21a4d56110f14a8db6d24ad612f189d2a326e4f4e63471` |
| C14 | RTK command activation uses the real local rtk.exe in all ten RTK cells | LATEST_6_ARM_REPORT.md; LATEST_5_ARM_REPORT.md | **withdrawn** (audit: overstated) | rtk gain total_saved=0 in 10/10 cells; 24 of 51 RTK-arm commands exited non-zero; no hook installed (--ignore-user-config). RTK filtering never engaged. | rtk_gain.json per cell | `benchmark/audit_10_case/runs_latest_six_v3` (owner-machine only) | n/a (competitor) |
| C15 | TokenMe v3 vs v2: -5.06% total ... +2.53% cost; mean -4,610, CI [-22,036, 14,479] | LATEST_6_ARM_REPORT.md | **reproduced** (audit: verified) | All values reproduced; the CI includes 0. | repo bootstrap seed 17 | `benchmark/audit_10_case/runs_latest_six_v3` (owner-machine only) | v2 4869d00afee4fb9f40117b3e684b656cbf89533843b4fc9fd4a50913a7fe7036; v3 f3558bb3d8a865ffb0013b352a74b94c44dc975d907d36aeeadca287328b175c |
| C16 | Aggregate cost delta +$0.001416 (2.53%); paired bootstrap 95% about [-$0.000546, +$0.001100] | LATEST_6_ARM_REPORT.md | **restated** (audit: wrong) | That interval is for the per-case mean delta (point $0.000142). On the aggregate scale the 95% interval is [-$0.00546, +$0.01100]. | repo bootstrap seed 17 | `benchmark/audit_10_case/runs_latest_six_v3` (owner-machine only) | v3 f3558bb3d8a865ffb0013b352a74b94c44dc975d907d36aeeadca287328b175c |
| C17 | Older five-case pilot: TokenMe 4,758 vs Caveman 5,162 output (-7.83%); total 367,739 vs 422,425 (-12.95%) | BENCHMARK_RESULTS.md; LATEST_5_ARM_REPORT.md | **restated** (audit: verified-but-misleading) | Exact, but it is the 6th iteration on the same 5 tickets: +1.2%, +1.7%, -25.0%, +10.8%, +6.3%, -12.95%. Only v6 was published. | exact recount; selection disclosed | `benchmark/provider_total/runs_compact_v6` | `fa0313f06c0a1d0612e9032df330cf215993ededc212ebba563e4abb2e669229` |
| C18 | Older Luna audit: Normal 814,127, TokenMe 756,177 (-7.12%) | benchmark/audit_10_case/AUDIT_REPORT.md | **restated** (audit: wrong) | On-disk JSONL: Normal 836,810, Caveman 941,258, TokenMe 751,435 (-10.20%). Two runner invocations wrote to one artifact dir, so the published table cannot be reproduced. | exact recount | `benchmark/audit_10_case/runs_luna` (owner-machine only) | `4869d00afee4fb9f40117b3e684b656cbf89533843b4fc9fd4a50913a7fe7036` |
| C19 | Badge: 76 tests passing | README.md badge | **restated** (audit: verified) | 76 passed at 8de6180. The suite has grown since, so the badge no longer carries a hard-coded count. | python -m unittest discover -s tests | `tests` | n/a |
| C20 | Badge: no runtime dependencies | README.md badge; pyproject.toml | **reproduced** (audit: verified) | Only non-stdlib import is optional tiktoken inside try/except. | tests/test_invariants.py import allowlist | `tokenme` | n/a |
| C21 | Badge: Python 3.8+ | README.md badge; pyproject.toml | **restated** (audit: unverifiable) | Statically 3.8-compatible (scripts/lint_source.py L001) but never executed on 3.8; the CI 3.8 cells are written and have not run. The badge says 'declared'. | scripts/lint_source.py; .github/workflows/ci.yml (not run) | `tokenme` | n/a |
| C22 | adaptive_route() keeps the safety core; the four optimizer primitives | README.md 'Four optimizer primitives' | **restated** (audit: overstated) | None of the four primitives is in the request path of the benchmarked run: the saving came from a 272-339 char hint chosen by three regexes. README now separates 'implemented today' from 'not implemented'. | route.json suppressed_layers; prompt.py compact path | `tokenme` | n/a |
| C23 | Old audit P0 remediation (signed ledger, hook schema, withdraw 92.7%, small skill) implemented | AUDIT_TOKENME_VS_RTK_CAVEMAN_PONYTAIL.md (gitignored) | **restated** (audit: verified-but-misleading) | P0 mostly done, but benchmark_results.csv with the old 'Winner' rows stayed at the repo root (now moved to benchmark/legacy/ with a WITHDRAWN header). P1.8 (calibrated quality guard) and P2.9-P2.12 (pre-registration, 30 pairs, k>=3, hidden tests) are not done. | tests/test_claims.py grep tests | `benchmark/legacy` | n/a |

## Confirmatory claims (generated)

Rows here come only from a pre-registered confirmatory run, written by
`python bench/report.py --sync` from `bench/results/c1/gates.json` and the
reports it lists. Do not edit them by hand; the rows above are the audit of
the earlier, exploratory claims.

<!-- tokenme:claims-block BEGIN (generated by bench/report.py --sync; do not edit) -->

None yet: no confirmatory run has been made (P4-2 not executed).

<!-- tokenme:claims-block END sha256=9660d8e6975a2d93ed6d00ca3429e045b674d3872f0110dc3f29327516c5703f -->

## How these values were recomputed

The audit parsed every `usage.jsonl` with its own reader (no `tokenme`
import), summed `turn.completed` usage per arm and re-ran the statistics:
bootstrap over cases (10,000 resamples, seed 12345), exact sign and Wilcoxon
tests, and the repository's own bootstrap (seed 17) where a report quoted it.
The totals in `benchmark/evidence/claims_audit.json` were derived a second time
from the same raw files for this ledger and match the audit.

`python benchmark/recompute.py --check CLAIMS.md` re-derives every
`reproduced` row from the raw runs (or, where they are not in the checkout,
from the committed census `benchmark/history/RUN_HISTORY.json`) and fails on
any token difference or a percentage off by more than 0.01pp.
`benchmark/history/RUN_HISTORY.md` lists every run directory, including the
unpublished variants and smoke runs, with its integrity flags.

## Owner checklist

These steps need the maintainer and are not done by this change:

- [ ] Correct the already-published external posts (LinkedIn, Threads and any
      other copy of the old headline) with a link to this file.
- [ ] Do not commit the untracked `TOKENME_V3_SHOWCASE_EN.md` in its current
      form: it repeats the withdrawn headline and competitor ranking.
- [ ] Keep the raw run directories listed above until a confirmatory run
      replaces them; they are the only source for the "owner-machine only"
      rows.
