# TokenMe vs RTK, squeez, token-optimizer, ponytail and caveman: strict head-to-head (exploratory)

> **Status: exploratory.** Every result here comes from one machine, one
> model, k = 3, and a task pack the TokenMe side wrote. The tasks are fresh
> but not blind. None of it is a confirmatory claim. The protocol was fixed
> before the full run (`PROTOCOL.md`); every deviation is listed under
> "Threats".

## Round 4b (post-hoc rerun, exploratory)

Round 4b reruns the two round-4 tasks on which TokenMe never acted, after
the pytest `-q` fix. It is pre-registered in `PROTOCOL.md` and post-hoc by
design. The setup was baseline and tokenme_r4 × 2 tasks × k = 3, so 12
sessions. All 12 passed their checks. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/agentic_r4b.json#arms class=exploratory -->
<!-- evidence: benchmark/h2h_claude/results/agentic_r4b.json#arms.tokenme_r4.vs_baseline_cost_usd_pct.per_task class=exploratory -->

| task | baseline cost | tokenme cost | Δ cost | what TokenMe did |
|---|---:|---:|---:|---|
| r4_pytest_fail | $0.0460 | $0.0387 | **-15.7%** | the wrapper compressed 8,435 to 2,073 chars in all 3 sessions |
| r4_diff_big | $0.0432 | $0.0535 | +23.9% | nothing: every `git diff` was piped into `grep` |

- **pytest -q:** the fix works in real sessions. The model needed the same
  number of turns, and each session got the failing ids from the shorter
  output.
- **git diff:** in all 6 sessions, baseline and TokenMe alike, the model
  ran `git diff | grep ...`. Output piped into a content filter stays raw by
  design, so the diff overview was again not exercised. The +23.9% comes
  from extra turns in 2 of 3 TokenMe sessions, not from anything TokenMe
  did.
- **Status:** the overall CI over 2 tasks is -15.7% to +23.9%, so there is
  no detectable difference. It replaces no round-4 number. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/agentic_r4b.json#arms.tokenme_r4.vs_baseline_cost_usd_pct class=exploratory -->

---

## Round 4 (sealed fresh pack, exploratory)

Round 4 is pre-registered in `PROTOCOL.md`. It measures the TokenMe changes
listed there: per-line secret gate, diff overview, diagnostics kind, wider
wrapper and opt-in spill.

The 5-task pack was written by a fresh-context subagent that never saw
TokenMe's compressor, and it was sealed by sha256 before any arm ran. It is
the same model as the TokenMe side, so it is not an independent corpus.

### Agentic, sealed pack (90 sessions, exploratory)

The setup was 6 arms × 5 tasks × k = 3. Δ cost is against baseline, with a
95% bootstrap CI over 5 tasks. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/agentic_r4.json#arms class=exploratory -->

| arm | checks passed | Δ cost (95% CI) | verdict |
|---|---:|---|---|
| **tokenme** (hook + wrapper + spill) | **15/15** | -0.6% [-16.9, +15.7] | no detectable difference |
| rtk | 13/15 | -1.5% [-22.2, +22.9] | no detectable difference |
| baseline | 12/15 | — | — |
| squeez | 12/15 | +24.7% [+13.6, +38.4] | costs more |
| ponytail | 12/15 | +13.8% [+6.4, +20.8] | costs more |
| caveman | 11/15 | +7.4% [+3.2, +12.7] | costs more |

What the cells show (exploratory):
<!-- evidence: benchmark/h2h_claude/results/agentic_r4.json#per_task_pass class=exploratory -->
- **Answer quality: TokenMe was the only arm to pass every check.** On
  `mypy pkg` (152 errors, 22 with `[arg-type]`), baseline, ponytail and
  caveman failed all 3 sessions, and RTK and squeez failed 2 of 3.
  - Baseline saw the full 10,039-character output and still missed 6
    locations.
  - TokenMe's wrapper showed the digest (8,553 characters, grouped per file
    with the code on each line), and all 3 sessions listed all 22.
- **ruff:** -28.8%. The wrapper turned 11,738 characters with code frames
  into 6,013, and the model no longer re-ran ruff with `--select`.
- **rg with a fake credential on one line:** the per-line secret gate let
  the output be compressed (9,889 to 4,329 characters) with the credential
  line shown whole. Cost moved +1.2%, inside noise.
- **git diff (about 70k characters):** +26.8%, but TokenMe never acted on
  it. The model never ran a bare `git diff`; it always piped it into
  `grep` or `awk`, which every compressor passes through. The spill
  overview was therefore not exercised. This gap is model-behaviour noise
  (3 to 5 turns per session), not a TokenMe effect.
- **Failing `pytest -q`:** the wrapper ran, but the output passed through
  unchanged (+0.6%). This was a bug: the pytest kind did not recognise a
  failing `-q` run, whose counts line is bare. It was fixed after this
  round, with a regression test. The fixed version cut this output from
  2,046 to 477 tokens in an offline check (post-hoc). The round-4 session
  numbers are from before the fix.
- **The hook fired in 8 of 15 cells:** mypy 3, ruff 3 and rg 2.
<!-- evidence: benchmark/h2h_claude/results/agentic_r4.json#arms.tokenme_r4.vs_baseline_cost_usd_pct.per_task class=exploratory -->

### Real commands, same 32 items (exploratory)

These are the same commands as rounds 2 and 3. The extractor and the rules
are unchanged. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/offline_r4.json#summary.all class=exploratory -->

| all 32 items | saved | core recall | full recall | lossy items | fact-safe saved |
|---|---:|---:|---:|---:|---:|
| **tokenme** | 41.9% | **100.0%** | 89.7% | **0** | **41.9%** |
| token-optimizer | 60.8% | 84.5% | 43.8% | 5 | 31.8% |
| rtk | 63.9% | 23.1% | 20.1% | 13 | 4.0% |
| tokenme `--level safe` | 10.6% | 94.1% | 94.2% | 4 | 1.7% |
| squeez | 85.0% | 5.7% | 4.0% | 24 | 0.2% |

On the 24 items under 20k tokens, TokenMe's fact-safe saving is 59.8%
(token-optimizer 35.1%, RTK 28.3%), still with 0 lossy items. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/offline_r4.json#summary.under_20k_tokens class=exploratory -->

The change from round 3 (exploratory):
- **All 32 items:** fact-safe saving went from 8.3% to 41.9%. TokenMe now
  leads token-optimizer here (31.8%).
- **rg:** the per-line secret gate opened the large rg outputs (54.0% on
  rg).
- **git diff:** the diff overview opened the large diffs (13.9% on git
  diff; token-optimizer still saves 98.3% there).
- **The cost is in full facts:** TokenMe's full-fact recall fell from 99.6%
  to 89.7%. Digests drop matched-line text and changed lines past the
  overview budget. All of it stays one `tokenme recall` away, but that is
  not counted as kept.
<!-- evidence: benchmark/h2h_claude/results/offline_r4.json#summary.by_program class=exploratory -->

---

# Round 3

## Round 3 (post-hoc for TokenMe)

Round 3 is pre-registered in `PROTOCOL.md`. It measures two TokenMe changes
that answer gaps found in round 2:
- **Failing output is now compressed.** An opt-in PreToolUse wrapper
  (`--compress-pre`) routes plain pytest and cargo test runs through
  `entry.py run --`. It never returns a `permissionDecision`.
- **The secret gate's `key_value` class is narrower.**

Both changes were made **after** round 2 showed the gaps, so round 3 is
post-hoc for TokenMe on these 4 tasks. Exploratory.

### Agentic, bulky-output tasks (48 sessions, exploratory)

The setup was 4 arms × t9 to t12 × k = 3, all 48 sessions passed, and the
baseline was fresh. The CI is over 4 tasks. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/agentic_r3_bulky.json#arms class=exploratory -->

| arm | Δ cost (95% CI) | Δ output tokens | tool results rewritten |
|---|---|---:|---|
| tokenme + wrapper | **-26.5% [-40.3, -12.3]** | -21.3% | **12/12 cells** |
| rtk | -15.7% [-32.5, +1.0] | +9.6% | 6/12 cells |
| squeez | -3.6% [-34.8, +48.6] | +24.3% | 12/12 cells |

Per task, cost against baseline (exploratory):
<!-- evidence: benchmark/h2h_claude/results/agentic_r3_bulky.json#arms.tokenme_pre.vs_baseline_cost_usd_pct.per_task class=exploratory -->

- **pytest (failing, exploratory):** TokenMe went from +0.7% in round 2 to **-20.4%**.
  RTK was -21.3% and squeez -20.0%. In one inspected session, the model saw
  1,010 characters instead of 10,040 and still answered correctly.
- **git log --stat:** TokenMe -34.0%, squeez -31.5%, RTK +1.5%.
- **ls -la:** TokenMe -46.7%, RTK -43.4%, squeez -38.2%.
- **rg:** TokenMe -5.1%, RTK +0.4%, squeez +75.2%. squeez's collapse again
  led the model to re-run the command.
<!-- evidence: benchmark/h2h_claude/results/agentic_r3_bulky.json#arms class=exploratory -->

### Real commands, after the secret-gate change (exploratory)

These are the same 32 commands. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/offline_r3.json#summary.under_20k_tokens class=exploratory -->

| 24 items under 20k tokens | saved | core recall | fact-safe saved | lossy items |
|---|---:|---:|---:|---:|
| tokenme | 42.3% | 100.0% | **42.3%** | **0** |
| token-optimizer | 50.1% | 93.8% | 34.8% | 2 |
| rtk | 54.4% | 53.8% | 28.1% | 6 |
| squeez | 87.1% | 15.6% | 1.6% | 17 |

The secret-gate change moved little on this machine (exploratory):

- One more rg output is now compressed (exploratory).
- The large rg and diff outputs that are still refused hold
  secret-shaped test fixtures, so refusing them is correct.
- Those outputs are also over Claude Code's inline cap.

On all 32 items (exploratory), token-optimizer still leads on fact-safe saving: 26.7%
against 8.3%.
<!-- evidence: benchmark/h2h_claude/results/offline_r3.json#summary.all class=exploratory -->

### Security note (exploratory)

- **The wrapper is an exception to the P0-6 invariants, approved by the
  owner.** It is narrow:
  - only the shapes `test_invariants.wrapper_rewrite_ok` accepts;
  - `subprocess` only inside `prewrap.run` and `entry._run_wrapper`;
  - two seeded mutants must be killed.
- **Permission rules apply to the wrapped command.** An allow rule for
  `pytest` does not match it, so the user is prompted instead.
- **The wrapped command's stdout appears when it ends** and is not
  streamed.

---

# Round 2

## Round 2

Round 2 is pre-registered in `PROTOCOL.md`. It changes three things:

- TokenMe's digest level became the product default.
- Two competitors were added:
  - **squeez**, claudioemmanuel/squeez f2c6184 (v1.49.3), with its own
    hooks;
  - **token-optimizer**, alexgreensh/token-optimizer bbf3b8c (v5.13.73).
- Four tasks with bulky output were added (t9 to t12).

The setup was:

- **Agentic run:** 216 Claude Code sessions, 6 arms × 12 tasks × 3
  replicates, model alias `sonnet`. All 216 passed.
- **Real-command comparison:** 32 commands. It covers token-optimizer as
  well: through its own Bash compressor, called in-process.

Exploratory throughout. The tasks are not blind, and the bulky family has
only 4 tasks.

### Agentic, bulky-output tasks (t9 to t12, exploratory)

The prompt names a command whose full output reaches the model: pytest with
300 tests, `git log --stat` over 60 commits, `ls -la` over 260 files, and
`rg` with 118 matches. Δ is against baseline, with a 95% bootstrap CI over
**4 tasks**, so the intervals are wide. Exploratory.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms class=exploratory -->

| arm | pass | Δ cost (95% CI) | Δ output tokens | tool results rewritten |
|---|---:|---|---:|---|
| tokenme (digest default) | 12/12 | -23.4% [-44.6, -2.2] | -27.9% | 9/12 cells |
| rtk | 12/12 | -21.5% [-42.1, -5.0] | -11.3% | 6/12 cells (10,425 tokens saved) |
| squeez | 12/12 | -6.1% [-41.8, +47.2] | +4.1% | 12/12 cells |
| caveman | 12/12 | -9.7% [-22.8, +3.3] | -30.2% | — |
| ponytail | 12/12 | -3.5% [-16.9, +9.9] | -21.8% | — |

Per task, cost against baseline (exploratory):
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms.tokenme.vs_baseline_cost_usd_pct.per_task class=exploratory -->

- **git log --stat (exploratory):** TokenMe -35.0%, squeez -27.1%, RTK -13.5%.
- **ls -la:** TokenMe -54.3%, RTK -51.6%, squeez -49.0%. caveman and
  ponytail, which compress nothing, also came in at -27% and -23% here, so
  part of this gap is run-to-run noise.
- **pytest (failing):** RTK -21.5%, squeez -20.4%, TokenMe **+0.7%**.
  TokenMe never touches it, because a failing command reaches Claude Code's
  `PostToolUseFailure` event, which a hook cannot rewrite. RTK and squeez
  rewrite the command before it runs, at PreToolUse. This is TokenMe's
  largest gap.
- **rg:** TokenMe -5.0%, RTK +0.4%, squeez **+72.0%**. squeez collapsed the
  matches per file, and the model then re-ran raw `rg` to get the lines.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms.squeez.vs_baseline_cost_usd_pct.per_task class=exploratory -->

### Agentic, round-1 tasks (t1 to t8, exploratory)

On the 8 round-1 tasks, outputs are small. Δ cost against baseline, with a
95% CI over 8 tasks. Exploratory: run-to-run noise was about ±5% in round
1's A/A arm.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_base.json#arms class=exploratory -->

| arm | Δ cost (95% CI) | verdict |
|---|---|---|
| tokenme | +0.5% [-2.6, +3.8] | no detectable difference |
| rtk | -4.6% [-8.8, -1.1] | borderline (inside the round-1 noise band) |
| squeez | +15.1% [-6.0, +50.5] | no detectable difference |
| ponytail | +8.9% [+5.4, +12.6] | costs more |
| caveman | +2.2% [-3.5, +9.8] | no detectable difference |

### Real commands, five tools (exploratory)

These are the same 32 live commands with the neutral fact extractor.
**Recall stores are not counted as kept**, for TokenMe (`tokenme recall`)
or squeez (`squeez_retrieve`). Both can restore raw, but the model must
first decide to ask. Exploratory, one machine.
<!-- evidence: benchmark/h2h_claude/results/offline_r2.json#summary.under_20k_tokens class=exploratory -->

| 24 items under 20k tokens | saved | core recall | fact-safe saved | lossy items |
|---|---:|---:|---:|---:|
| tokenme (digest default) | 41.9% | 100.0% | **41.9%** | **0** |
| token-optimizer | 50.1% | 93.5% | 34.9% | 2 |
| rtk | 54.5% | 53.6% | 28.1% | 6 |
| tokenme safe | 18.7% | 97.1% | 11.7% | 1 |
| squeez | 87.2% | 15.5% | 1.6% | 17 |

On all 32 items, the picture changes (exploratory):
<!-- evidence: benchmark/h2h_claude/results/offline_r2.json#summary.all class=exploratory -->

- **token-optimizer leads on fact-safe saving (exploratory): 25.5% against 8.4% for
  TokenMe.** It shrank the large diffs by 97.7% and kept every changed path,
  but only 47.8% of the full facts.
- **TokenMe passes large rg and diff outputs through raw.** Its secret gate
  refuses source lines such as `token = ...`, and its default no longer
  digests diffs.
- **squeez saves the most (84.7%) but keeps 5.7% of core facts.** It
  replaces most output with a summary and a stash key.
<!-- evidence: benchmark/h2h_claude/results/offline_r2.json#summary.by_program class=exploratory -->

### Round-2 verdict (exploratory)

- **TokenMe's digest default is the most fact-faithful compressor here
  (exploratory).**
  It had 100% core recall with 0 lossy items, and the best fact-safe saving
  under 20k tokens. Where output is bulky and succeeds, it cut session cost
  as much as RTK did. The CIs are over 4 tasks, so this is a direction, not
  a finding.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms.tokenme class=exploratory -->
- **It loses on failing output and on large rg and diff outputs:**
  - failing commands cannot be rewritten after they run;
  - the secret gate is too broad.
  
  These two gaps are where RTK, squeez and token-optimizer pull ahead.
- **squeez's aggressive collapse can backfire (exploratory).** On rg it led
  the model to re-run the command, at +72% cost.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms.squeez class=exploratory -->
- **No compressor beat noise on small-output tasks.** ponytail again cost
  more.

### Round-2 threats

- **token-optimizer escaped the sandbox.** In the round-2 smoke test its
  Claude Code hooks wrote the real `~/.claude/settings.json`: a
  UserPromptSubmit hook, a statusLine and `cleanupPeriodDays`. It also
  created `~/.claude/token-optimizer` and `~/.cache/token-optimizer`. This
  happened although `HOME`, `USERPROFILE` and `CLAUDE_CONFIG_DIR` were set
  per cell. The file was restored from a hash-verified copy and the folders
  were removed. Its agentic arm was dropped, so it was scored only through
  its Bash compressor. That leaves out its other layers: read cache,
  checkpoints and compaction help.
- **squeez's PreToolUse hook returns `permissionDecision: allow`.** Its
  rewrites therefore skip Claude Code's permission prompt. This run used
  `bypassPermissions` anyway.
- **The bulky family is small (exploratory).** It has 4 tasks with k = 3.
  caveman and ponytail, which compress nothing, moved as much as -27% on
  one task.
<!-- evidence: benchmark/h2h_claude/results/agentic_r2_bulky.json#arms.caveman.vs_baseline_cost_usd_pct.per_task class=exploratory -->

---

# Round 1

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

These are 34 read-only commands, rerun live after the `git log --stat` fix
in TokenMe (every changed path now survives at both levels). The
repositories had moved on since the first run, so the item set differs
slightly; no output exceeded 200k tokens this time. Exploratory. Each
command was run three ways:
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
| all 34 | rtk | 61.8% | 23.2% | 4.4% | 15 |
| all 34 | tokenme safe | 3.0% | 99.2% | 1.9% | 1 |
| all 34 | tokenme digest | 8.9% | 100.0% | 8.9% | 0 |
| 26 under 20k tokens | rtk | 54.7% | 53.2% | 28.0% | 8 |
| 26 under 20k tokens | tokenme safe | 18.9% | 97.3% | 12.0% | 1 |
| 26 under 20k tokens | tokenme digest | 42.1% | 100.0% | 42.1% | 0 |

Per command family (exploratory):
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.by_program class=exploratory -->

- **rg (7 items, exploratory).** RTK saved 62.7% with 0% core recall,
  lossy on all 7. On this Windows machine, `rtk rg -n PATTERN` printed
  `line:text` with **no file paths at all**. In one checked case, 47 of 47
  lines had no path. TokenMe compressed one of the 7 rg outputs and passed
  the other six through raw (1.8% saved).
- **git log (8 items).** All three arms kept every core and full fact.
  Digest saved 44.1%, RTK 13.1% (it passes `--stat` logs through) and the
  safe level 12.0% (it now keeps every stat line verbatim).
- **ls (6), pytest (3), git diff (4), git status (4), cargo (2).**
  - ls: digest kept every fact at 76.6%; RTK saved 83.6% but dropped names
    (46.9% core recall).
  - pytest: every arm kept every fact; RTK 90.9%, digest 84.1%.
  - git diff: RTK saved 82.6% but kept only 18.0% of the full facts (most
    changed lines); TokenMe passed diffs through.
  - git status: RTK only (51.0%), every fact kept. cargo: RTK saved 93.4%
    but lost a fact on both items; TokenMe saved 55.3% with all kept.
<!-- evidence: benchmark/h2h_claude/results/offline_rtk_vs_tokenme.json#summary.by_program class=exploratory -->

## 3. h2h seed, original facts (exploratory, in-sample)

This is the 14-item seed with its original must-survive facts. RTK runs in
pipe mode through the existing adapter. It is in-sample for TokenMe.
<!-- evidence: benchmark/h2h_claude/results/seed_rtk.json#summary class=exploratory -->

| arm | saved (all 14) | fact-safe (all 14) | saved (7 reachable) | fact-safe (reachable) |
|---|---:|---:|---:|---:|
| rtk (pipe) | 67.8% | 41.8% | 26.6% | 26.6% |
| tokenme safe | 8.5% | 8.5% | 31.8% | 31.8% |
| tokenme digest | 20.8% | 20.8% | 54.6% | 54.6% |

On the seed, RTK covers kinds TokenMe passes through, such as a service log
and a git diff, so it saves more overall. TokenMe's digest leads on the items a
Claude Code hook can actually reach. In pipe mode RTK lost facts on one
item, a git diff where 2 of 9 facts were kept.

## Verdict (exploratory)

- **On the tool-output layer, which is what TokenMe competes on:**
  - RTK saves more raw tokens;
  - TokenMe's digest keeps far more facts;
  - on fact-safe saving below 20k tokens TokenMe's digest leads: 42.1%
    against 28.0% for RTK, with no lossy item;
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
  the TokenMe side, and TokenMe's `git log --stat` handling was fixed after
  the first scoring showed it dropped stat paths. Section 2 is therefore
  partly post-hoc for TokenMe. The fact tiers decide part of the ranking
  (RTK drops rg paths).
- **Agentic run predates the fix.** The 144 sessions used TokenMe before
  the stat-path fix. Its hook never rewrote an output there, so the result
  is unaffected.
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
- **Corrected: no `compress()` performance problem.** An earlier version
  of this report said `compress()` took 176 s on a 5.8 MB diff. That time
  was spent in this benchmark's own fact matcher. Measured directly,
  `compress()` handles that diff in under 0.1 s and a 4.6 MB marker-free
  diff in 1 to 5 s, and inputs over 16 MiB are already refused.
