# Legacy synthetic fixture measurements

Status: **withdrawn as a performance benchmark**.

The previous document described TokenMe as the winner with 92.7% average
reduction. That claim was not supported by live agent runs. As the original
methodology stated, the Caveman, Ponytail, and TokenMe outputs were hand-authored
from their documentation and expected compression patterns. Counting those files
with `tiktoken` verifies their size, but cannot verify model behavior, quality,
total tokens, or cost. The old table is kept, withdrawn, at
`benchmark/legacy/benchmark_results.csv`.
<!-- evidence: benchmark/evidence/claims_audit.json#claims.C23 class=offline -->

The files under `benchmark/bench_inputs/` and `benchmark/bench_outputs/` remain
only as deterministic examples for exercising `tokenme count`, `compare`, and
the quality guard. They must not be averaged into an overall tool ranking.

The earlier subagent experiment is retained under
`benchmark/independent_codex/`; it does not claim provider-total token savings
because the required usage telemetry was unavailable to its interface.

## Earlier in-sample batches (moved from the README)

These paragraphs were the README's benchmark section until P4-3. The
README now carries only the generated confirmatory block, so they live here,
unchanged and still exploratory. [CLAIMS.md](CLAIMS.md) has every audited
value.

The former headline, 15.81% fewer total tokens (784,541 to 660,517 over ten
cases), reproduces exactly from the raw provider JSONL. It is still one batch
with n=10 cases and k=1 session per cell, measured in-sample. Its bootstrap
95% CI is [-33.1%, +0.4%], so the result is **not significant** (sign test
p=0.754, Wilcoxon exact p=0.131). One outlier baseline cell supplies 43% of the
saving. The more robust estimate is about -10%, and its CI also includes 0.
<!-- evidence: benchmark/evidence/claims_audit.json#stats.headline class=exploratory -->

A fair summary of the earlier batches: pasting skill text into a Codex prompt
on Windows raised total tokens (Caveman mean +7.3% over 6 batches, Ponytail
+8.4% over 4). RTK was not functional in that setup: its filter saved nothing
in 10/10 cells. TokenMe's compact hint is about -10% on its own tuned pack, with
a CI that includes 0. The competitor arms were prompt-text imitations, not the
shipped products, so no ranking is claimed. All of this is exploratory.
<!-- evidence: benchmark/evidence/claims_audit.json#stats.noise class=exploratory -->

Two effects look real even at this size, and both are exploratory: output
tokens fell 11.09% (the only metric whose CI excludes 0), and the prose cases
got shorter, partly because the policy forbade the agent's word-count
self-check. Reasoning rose 30.5% and the tool-heavy cases rose 11.7%.
<!-- evidence: benchmark/evidence/claims_audit.json#stats.headline.strata_pct class=exploratory -->

## Valid future benchmark requirements

A publishable total-token claim must include:

- pre-registered tasks, versions, exclusions, and analysis;
- independent paired agent sessions with identical tasks;
- provider-reported input, cached input, output, and reasoning usage;
- `total_tokens = input_tokens + output_tokens`, without double-counting cached
  input or reasoning components;
- deterministic or blinded semantic scoring;
- raw JSONL/session artifacts, failures, and uncertainty intervals.

## Actual provider-total pilot (2026-08-07)

The requirements above are now exercised by the paired Codex suite in
[`benchmark/provider_total/`](benchmark/provider_total/). It ran five fresh
sessions per arm (baseline, adaptive TokenMe, Caveman, Ponytail, and RTK), with
the same five tickets, `gpt-5.6-sol` at low reasoning effort, provider JSONL,
and one deterministic quality predicate for each assigned ticket. Total is
`input_tokens + output_tokens`; cached input and reasoning output are reported
as components and are not added again.

For public product naming, the current implementation is **TokenMe v2**. The
`v3` and `v6` labels below are internal benchmark-rerun identifiers, not
product-version names.

An earlier provider pilot table is in
[`benchmark/provider_total/RESULTS.md`](benchmark/provider_total/RESULTS.md). The
pilot is small and exploratory; neither the earlier table nor the current
rerun is a universal claim.

The current TokenMe v2 output-summary rerun (internal artifact id `v6`) is in
[`benchmark/provider_total/runs_compact_v6/RESULTS.md`](benchmark/provider_total/runs_compact_v6/RESULTS.md).
It measured TokenMe at 4,758 output tokens versus Caveman at 5,162
(-7.83%), with 5/5 quality checks for both. The v6 total was 367,739 versus
422,425 baseline (-12.95%). This is an exploratory, in-sample n=5 pilot, and
the v6 output delta's bootstrap interval crosses zero.
<!-- evidence: benchmark/evidence/claims_audit.json#runs.runs_compact_v6 class=recomputed-historic -->

v6 was the sixth TokenMe iteration on the same five tickets, and only v6 was
published. The six iterations gave +1.2%, +1.7%, -25.0%, +10.8%, +6.3% and
-12.95% total versus their baselines, and in v3, v4 and v5 TokenMe's output
was above Caveman's. Read the v6 figure as one draw from that in-sample
spread, not as a measured improvement. See [CLAIMS.md](CLAIMS.md) (C17).
<!-- evidence: benchmark/evidence/claims_audit.json#stats.pilot_iterations_5case_pct class=exploratory -->

The first read-only wiring attempt remains local and is excluded from the
public `RESULTS.json`.
