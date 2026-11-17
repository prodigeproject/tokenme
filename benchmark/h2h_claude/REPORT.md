# TokenMe vs RTK, ponytail and caveman: strict head-to-head (exploratory)

> **Status: exploratory.** Every result here comes from one machine, one
> model, k = 3, and a task pack the TokenMe side wrote. The tasks are fresh
> but not blind. None of it is a confirmatory claim. The protocol was fixed
> before the full run (`PROTOCOL.md`); every deviation is listed under
> "Threats".

The comparison has three parts:

1. **Agentic.** 144 real Claude Code sessions (`claude -p`, model alias
   `sonnet`, version 2.1.123), 6 arms × 8 tasks × 3 replicates. Each arm runs
   its shipped mechanism:
   - RTK: its PreToolUse hook, built from fcc2eb0;
   - ponytail: its plugin at 96608e0;
   - caveman: its SKILL.md, injected at SessionStart;
   - TokenMe: its PostToolUse compress hook, safe level and digest level.
2. **Deterministic, real commands.** 34 read-only commands on four local
   repositories plus small pytest and cargo projects. Each command is run raw
   and as RTK's own hook rewrites it, and TokenMe compresses the raw output.
   A neutral fact extractor scores every arm.
3. **Deterministic, h2h seed.** The 14-item seed with its original
   must-survive facts. RTK runs in pipe mode.

Reproduce:

- agentic: `run.py`, then `analyze.py`;
- real commands: `offline_compare.py`;
- seed: `seed_compare.py`.

Each script's docstring gives its exact arguments.

## 1. Agentic sessions (exploratory)

Every arm passed every task: 24/24 cells each, 144/144 overall. Δ is the
paired difference against baseline, averaged per task, with a 95% bootstrap
CI over the 8 tasks. Exploratory: one batch on one machine.
<!-- evidence: benchmark/h2h_claude/results/agentic_summary.json#arms class=exploratory -->

| arm | pass | mean cost (USD) | Δ cost (95% CI) | Δ output tokens | mechanism fired |
|---|---:|---:|---|---:|---|
| baseline | 24/24 | 0.0561 | — | — | — |
| tokenme (safe) | 24/24 | 0.0547 | -2.4% [-4.8, -0.7] | -3.7% | **0/24 cells** (0 rewrites) |
| tokenme (digest) | 24/24 | 0.0565 | +1.6% [-1.9, +6.9] | +7.9% | **0/24 cells** (0 rewrites) |
| rtk | 24/24 | 0.0567 | +1.7% [-1.6, +5.0] | +6.1% | 12/24 cells; 20 commands, 3,162 tokens saved in total |
| ponytail | 24/24 | 0.0603 | +9.0% [+4.6, +13.3] | -1.6% | always (SessionStart) |
| caveman | 24/24 | 0.0619 | +11.9% [+3.7, +21.8] | +7.1% | always (SessionStart) |

**Read the TokenMe safe row as an A/A test, not a saving.** Its hook never
rewrote an output: all 16 Bash results it saw were `skipped_passthrough`,
because they were too small to pass the net-win gate. The arm differs from
baseline only in passive recording hooks. Its -2.4% is therefore run-to-run
noise. This exploratory result shows how wide the noise band is: anything
inside about ±5% on this batch cannot be told apart from baseline. The
protocol's decision rule labelled the row "saves". That was a false
positive, and it is overruled here.
<!-- evidence: benchmark/h2h_claude/results/agentic_summary.json#arms.tokenme class=exploratory -->

What the sessions show (exploratory):

- **Output compressors had almost nothing to compress.** Sonnet in Claude
  Code mostly runs narrow commands, such as `git log -S ... --oneline` or a
  piped `grep`, and uses the built-in Grep tool instead of Bash `rg`. The
  model saw a mean of 3,830 tool-result characters per baseline session.
  RTK handled 20 commands and saved 3,162 tokens across all 24 cells. That
  is about 0.2% of the RTK arm's 1.56 million total tokens, well inside the
  noise.
- **ponytail and caveman cost more on this batch.** Their CIs lie above the
  noise band:
  - ponytail added about 1,200 cache-creation tokens per session from its
    injected ruleset;
  - caveman added about 850 and used more turns (3.8 against 3.4). Its
    final answers were 29% shorter (406 against 574 characters), and on
    the prose task they kept all 10 facts. That saving is too small to pay
    for its injected context, at answer lengths this short.
- **Over-building signal (t7, exploratory).** ponytail and caveman wrote
  `slugify` in 6 non-comment lines, against 9.3 for baseline. All passed.
<!-- evidence: benchmark/h2h_claude/results/agentic_summary.json#arms class=exploratory -->
<!-- evidence: benchmark/h2h_claude/results/agentic_summary.json#t7_build class=exploratory -->

## 2. Real commands, neutral facts (exploratory)

These are 33 commands under 200k tokens (one 1.6M-token diff is excluded:
Claude Code would spill it to a file). Exploratory. Each command was run live:
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.excluded_over_cap class=exploratory -->

- **raw:** the command as typed;
- **rtk:** the command exactly as `rtk hook claude` rewrote it, on every item;
- **TokenMe:** `compress()` on raw, at the safe and the digest level.

The neutral fact extractor was written for this comparison, before scoring.

- **Core facts:** commit hashes and subjects, changed paths, file and line
  of each match, failing tests and counts, file names.
- **Full facts:** core facts plus authors, matched text, sizes and
  assertions.
- **Fact-safe saving:** counts only items that keep every core fact.

TokenMe's recall store holds raw byte-exact, but it is **not** counted as
kept. Exploratory, one machine.
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.all class=exploratory -->

| scope | arm | saved | core recall | fact-safe saved | lossy items |
|---|---|---:|---:|---:|---:|
| all 33 | rtk | 52.1% | 22.2% | 6.4% | 12 |
| all 33 | tokenme safe | 11.1% | 88.5% | 1.4% | 4 |
| all 33 | tokenme digest | 14.7% | 91.2% | 6.1% | 3 |
| 28 under 20k tokens | rtk | 53.5% | 52.6% | 29.9% | 8 |
| 28 under 20k tokens | tokenme safe | 23.7% | 81.2% | 6.4% | 3 |
| 28 under 20k tokens | tokenme digest | 40.0% | 87.4% | 28.4% | 2 |

Per command family (exploratory):
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.by_program class=exploratory -->

- **rg (7 items, exploratory).** RTK saved 57.6% with 0% core recall, lossy on all 7.
  On this Windows machine, `rtk rg -n PATTERN` printed `line:text` with
  **no file paths at all**. In one checked case, 47 of 47 lines had no path.
  TokenMe compressed one of the 7 rg outputs (38% saved, recallable) and
  passed the other six through raw.
- **git log (8 items).** RTK passed `--stat` logs through (0% saved) and
  saved 59 to 70% on plain logs with every fact kept. TokenMe saved more
  (65 to 75%) but dropped stat file lists: core recall was 43% safe and 53%
  digest, recallable but not kept.
- **ls (6), pytest (3), git diff (3), git status (4), cargo (2).**
  - ls: digest kept every fact at 76.6%; RTK saved 83.6% but dropped names
    (47% core recall).
  - pytest: both kept every fact; RTK 90.7%, digest 83.9%.
  - git diff: RTK kept the paths but dropped most changed lines (36% full
    recall).
  - git status and cargo: RTK only, small outputs.
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.by_program class=exploratory -->

## 3. h2h seed, original facts (exploratory, in-sample)

This is the 14-item seed with its original must-survive facts. RTK runs in
pipe mode through the existing adapter. It is in-sample for TokenMe.
<!-- evidence: benchmark/h2h_claude/results/seed_rtk.json#summary class=exploratory -->

| arm | saved (all 14) | fact-safe (all 14) | saved (7 reachable) | fact-safe (reachable) |
|---|---:|---:|---:|---:|
| rtk (pipe) | 67.8% | 41.8% | 26.6% | 26.6% |
| tokenme safe | 8.9% | 8.9% | 33.9% | 33.9% |
| tokenme digest | 20.8% | 20.8% | 54.6% | 54.6% |

On the seed, RTK covers kinds TokenMe passes through, such as a service log
and a git diff, so it saves more overall. TokenMe's digest leads on the items a
Claude Code hook can actually reach. In pipe mode RTK lost facts on one
item, a git diff where 2 of 9 facts were kept.

## Verdict (exploratory)

- **On the tool-output layer, which is what TokenMe competes on:**
  - RTK saves more raw tokens;
  - TokenMe's digest keeps far more facts;
  - on fact-safe saving below 20k tokens the two are level: 28.4% for
    TokenMe, 29.9% for RTK;
  - TokenMe never returns a lossy result that it cannot restore;
  - RTK's path-less rg output on Windows is a correctness problem, not a
    saving.
- **In real Claude Code sessions with Sonnet, no output compressor,
  TokenMe or RTK, moved total cost beyond noise.** The agent's own command
  choices leave little bulky output. A saving claim for any of these tools
  needs tasks where bulky output is unavoidable, and a sealed batch.
- The tool-output figures in this verdict are exploratory and come from
  section 2.
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.under_20k_tokens class=exploratory -->
- **The prompt-injection tools, ponytail and caveman, cost 9 to 12% more**
  on these short tasks, beyond noise. They shortened answers and code but
  did not pay back their injected context. The result may flip on long,
  chatty sessions, which this batch did not test.
<!-- evidence: benchmark/h2h_claude/results/agentic_summary.json#arms class=exploratory -->

## Threats

- **Not blind.** The tasks and the neutral fact extractor were written by
  the TokenMe side. The fact tiers decide part of the ranking: TokenMe drops
  stat file lists, and RTK drops rg paths.
- **Benchmark-only setup for TokenMe.**
  - The compress hook ran from a copy whose offline gate was forced to
    pass. The shipped hook stays off.
  - TokenMe's policy layer was off.
- **caveman was the SKILL.md copy, not the pinned plugin.**
- **Checker bug, fixed and rerun.** Before the fix, t3 and t7 failed in
  every arm because the checker called a Python without pytest. The checker
  was fixed and all 36 t3 and t7 cells were rerun in every arm. The first
  run's cells are discarded.
- **Narrow conditions.** One model (`sonnet`), k = 3, one Windows machine.
  RTK's Windows rg behaviour may not occur on Linux or macOS.
- **Performance finding.** TokenMe's `compress()` took 176 s on a 5.8 MB
  diff. The hook never sees such input: it skips anything over the inline
  cap and has a deadline. The library call has no size guard.
