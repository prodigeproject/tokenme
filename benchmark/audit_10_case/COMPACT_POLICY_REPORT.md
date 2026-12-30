# TokenMe v3 Compact Policy optimization audit

> **Status: exploratory, in-sample. Restated on 2026-11-03.** The real
> producing script was `run_v4.py` (commit `913a39c`, later renamed
> `run_v3_compact.py` and then `run_compact.py`). The treatment arm on disk is
> `tokenme_v4`, published here as "v3 Compact Policy", and the result root is
> `runs_v4_luna_2` (gitignored, owner-machine only). The run had a third arm,
> `tokenme_v3_before`, at +2.12% versus Normal. Two other same-day variants
> of this arm on the same ten cases were not reported: `runs_v4_luna_1`
> (+7.82%) and `runs_v4_prefix_luna_1` (-16.92%, 9/10 quality). The policy
> was tuned on these tickets. The headline 15.81% has a bootstrap 95% CI of
> [-33.1%, +0.4%] and is not significant (sign test p=0.754, Wilcoxon exact
> p=0.131). See [CLAIMS.md](../../CLAIMS.md), C01 to C13.
> <!-- evidence: benchmark/evidence/claims_audit.json#stats.variants_same_day class=exploratory -->

## Objective

The target was lower provider input, lower output and reasoning, stronger
cache reuse, and lower cost than an unmodified baseline. The change tested here
is deliberately narrow:

- `prose-only`: a compact read-only report policy that forbids fixture edits and
  unnecessary validation commands;
- `minimal-code`: a compact patch policy for helper/anti-overbuild tasks;
- `tool-heavy`: a compact bounded trajectory policy for the Bash-style
  inspect/search/diff/count tasks;
- the existing adaptive router still suppresses optional layer-3/layer-4 deltas
  when host economics are unknown;
- the code module now says to stop after one successful focused check.

This is a policy/measurement-layer change. It does not truncate provider tool
bytes, control Codex's hidden reasoning budget, or prove that a cache hit was
caused by TokenMe.

## Method

30 cells: ten identical cases x `baseline`, `tokenme_v3_before`, and
`tokenme_v4` (published as `tokenme_v3_compact`). The before arm loads TokenMe router/prompt from commit
`3a555c7`; the Compact Policy arm uses the working tree. Each cell is one independent
`gpt-5.6-luna`, reasoning-effort `low` session. All raw JSONL, prompts,
stderr, final files, and deterministic quality artifacts remain under the
ignored raw artifact root from the run; the public name is v3 Compact Policy.

The provider accounting contract is:

```text
total_tokens = input_tokens + output_tokens
reasoning_output_tokens is a subset of output_tokens

estimated_cost =
    fresh_input_tokens * $0.20 / 1M
  + cached_input_tokens * $0.02 / 1M
  + output_tokens * $1.20 / 1M
```

The dollar values are a Luna price-sheet estimate, not an invoice. Reasoning
is displayed separately but is not added twice.

## Provider result

Totals recomputed from the raw JSONL; one in-sample batch (n=10, k=1).
<!-- evidence: benchmark/evidence/claims_audit.json#runs.runs_v4_luna_2.arms class=recomputed-historic -->

| Arm | Total | Input | Cached input | Cache ratio | Fresh input | Reasoning (subset) | Output | Est. cost | Quality |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 784,541 | 771,540 | 631,040 | 81.79% | 140,500 | 1,833 | 13,001 | $0.056322 | 10/10 |
| TokenMe v3 before | 801,199 | 789,510 | 656,640 | 83.17% | 132,870 | 1,680 | 11,689 | $0.053734 | 10/10 |
| **TokenMe v3 Compact Policy** | **660,517** | **648,958** | **523,008** | **80.59%** | **125,950** | 2,392 | **11,559** | **$0.049521** | **10/10** |

### v3 Compact Policy versus the same-run baseline

In-sample point estimates. The total's bootstrap 95% CI is [-33.1%, +0.4%],
so the difference is not significant; only output's CI excludes 0.
<!-- evidence: benchmark/evidence/claims_audit.json#stats.headline class=exploratory -->
- total tokens: **-124,024 (-15.81%)**, in-sample, CI [-33.1%, +0.4%], not significant;
- input tokens: **-122,582 (-15.89%)**;
- fresh input: **-14,550 (-10.36%)**;
- output tokens: **-1,442 (-11.09%)**;
- estimated cost: **-$0.006801 (-12.08%)**;
- quality: **10/10** for both arms.

Reasoning did **not** fall: the Compact Policy reported 2,392 versus 1,833 (**+30.5%**).
<!-- evidence: benchmark/evidence/claims_audit.json#claims.C03 class=recomputed-historic -->
Because reasoning is already included in output billing, the lower visible/output
total still produced the lower estimated cost. A lower reasoning budget requires
provider/gateway enforcement; a prompt-only optimizer cannot guarantee it.
This and the cache figures below are in-sample values from the same batch.

### Cache interpretation

The absolute cached-input count is lower in the Compact Policy (523,008 versus 631,040) because
the entire request is smaller. The cache ratio is close but also slightly lower
(80.59% versus 81.79%). It would be misleading to market this run as
"highest cache-read." Absolute cache-read and lowest input are competing objectives when
the provider cache ratio is below 100%. TokenMe should report both absolute
cache-read and `cached_input / input` ratio, and a host/provider adapter should
own stable system-prefix placement and cache-affinity measurement.
In-sample, one batch.
<!-- evidence: benchmark/evidence/claims_audit.json#runs.runs_v4_luna_2.arms class=recomputed-historic -->

## Trajectory evidence

Across the ten cells, completed command executions and captured command-output
characters were (one in-sample batch):
<!-- evidence: benchmark/evidence/claims_audit.json#claims.C07 class=recomputed-historic -->

| Arm | Completed commands | Command-output chars | Largest single command |
|---|---:|---:|---:|
| Baseline | 30 | 55,762 | 9,849 |
| TokenMe v3 before | 27 | 81,785 | 18,805 |
| TokenMe v3 Compact Policy | 20 | 49,378 | 16,521 |

The Compact Policy reduced command count and aggregate command-output characters, but the
largest single command was still larger than baseline. The earlier ~90k event
was a trajectory outlier; this policy is advisory and is not a transport-level
hard ceiling.

Per-case, the Compact Policy was lower on six cases (`pony_csv_column`, `pony_strip_version`,
`prose_api`, `prose_arch`, `prose_release`, `prose_security`), effectively tied
on `rtk_errors` (+0.01%), and higher on `pony_dedupe` (+0.25%), `rtk_redact`
(+12.05%) and `rtk_routes` (+22.51%). The whole tool-heavy stratum got worse
(+11.7%). One case, `pony_csv_column`, supplies 43% of the total saving: its
baseline (114,674) is the largest of 11 Normal replicates of that case. Without
it the in-sample delta is -10.55%.
<!-- evidence: benchmark/evidence/claims_audit.json#stats.headline class=exploratory -->

The paired mean total-token delta was -12,402, but the deterministic bootstrap
95% interval was [-25,609, +465], which includes 0. Sign test p=0.754, Wilcoxon
exact p=0.131. This in-sample task pack is not evidence of an improvement.
<!-- evidence: benchmark/evidence/claims_audit.json#claims.C10 class=recomputed-historic -->

## Decision and next step

~~Keep the v3 Compact Policy: in this run it achieved the requested lower
input, lower output, lower command trajectory, and lower estimated cost while
preserving deterministic quality.~~ **Withdrawn (2026-11-03).** The difference
is not significant, the quality gate is at its ceiling and cannot tell arms
apart, and part of the prose saving came from forbidding the agent's word-count
self-check. The policy stays as an exploratory option until a pre-registered,
out-of-sample run decides it. Do not claim lower reasoning or highest absolute
cache-read either. See [CLAIMS.md](../../CLAIMS.md), C13.

The next production-level additions belong in the host/provider adapter:

1. expose a real `reasoning_budget_hint` and enforce it only when quality gates
   pass;
2. place a stable policy in the provider's actual system/developer prefix and
   measure cache transitions, rather than moving user-prompt text ahead of the
   task (which broke the benchmark's final-response contract);
3. enforce a byte/token ceiling around tool output with truncation metadata and
   a safe continuation path.
