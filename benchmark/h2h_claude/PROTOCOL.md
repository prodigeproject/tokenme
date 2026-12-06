# Claude Code head-to-head: protocol (fixed before any arm ran)

## Question

On the same coding-agent tasks in Claude Code, how do TokenMe (safe and
digest compression), RTK, ponytail and caveman compare with a plain baseline
on:

1. task success, checked deterministically;
2. provider-reported tokens and cost.

## Arms

Each arm uses the shipped mechanism wherever possible.

| arm | mechanism | version |
|---|---|---|
| baseline | no hooks, no plugins | Claude Code as installed |
| tokenme | `tokenme print-hooks --compress` (record, response and PostToolUse Bash compress), `TOKENME_COMPRESS=bash`, safe level | working tree at 2ba7681 |
| tokenme_digest | same, plus `TOKENME_COMPRESS_LEVEL=digest` | 2ba7681 |
| rtk | PreToolUse Bash hook `rtk hook claude`, built from source, `rtk` on PATH, per-cell `RTK_DB_PATH` | rtk-ai/rtk fcc2eb0 (v0.49.0) |
| ponytail | `--plugin-dir` on the real plugin checkout (SessionStart, SubagentStart and UserPromptSubmit hooks) | DietrichGebert/ponytail 96608e0 (v5.3.3) |
| caveman | SessionStart hook that prints caveman's SKILL.md, the same injection its plugin does | local SKILL.md copy; not the pinned plugin commit |

Known deviations, stated up front:

- **TokenMe's compress hook runs from a benchmark copy whose offline gate
  flag is forced to `passed: true`.** In the shipped product the hook stays
  off until the P3-4 gate passes. Here it is measured as if it had shipped.
- **TokenMe's policy layer (`TOKENME_POLICY`) is off**, because that is its
  default. TokenMe is therefore measured only on tool-output compression,
  not on response style.
- **caveman is the skill text, not the full plugin.** It is the local
  SKILL.md, injected by an equivalent SessionStart hook.

## Isolation

Every cell runs a fresh generated workspace and one `claude -p` session with
these flags:

- `--setting-sources ""`, so no user or project settings and no user
  plugins;
- `--strict-mcp-config`, so no MCP servers;
- `--settings <arm file>`;
- `--no-session-persistence`, `--permission-mode bypassPermissions` and
  `--max-turns 30`.

The model is the `sonnet` alias. `XDG_CONFIG_HOME` points into the sandbox.
The answer key is removed from the workspace before the session and restored
only for the check.

## Tasks

The 8 tasks in `tasks.py` were written for this run. They have fixed seeds
and are not the in-sample audit_10_case or h2h seed tasks.

- **Tool output (6 tasks):** git log, rg, pytest, git diff, `ls` and a build
  log.
- **Prose (1 task):** an incident summary that must keep 10 facts.
- **Build (1 task):** implement `slugify`. Lines of code and new files are
  recorded as the over-building signal.

The author is the TokenMe developer's assistant, so this is **not an
independent corpus**. It is fresh but not blind.

## Design and analysis

- **Replicates:** k = 3 per (arm, task), so 6 × 8 × 3 = 144 sessions.
- **Run order:** arms are interleaved within each task and replicate.
- **Primary metrics, per arm:**
  - pass rate (all 24 cells);
  - total tokens: input, cache creation, cache read and output;
  - cost in USD (`total_cost_usd` from `claude -p`);
  - output tokens.
- **Comparisons:** each arm against baseline, as a paired difference per
  (task, replicate), with a bootstrap 95% CI over tasks.
- **Decision rule:** an arm "saves" only if:
  - its cost CI lies wholly below 0; and
  - its pass rate is not lower than baseline's by more than one cell.
  
  Anything else is "no detectable difference".
- **Mechanism checks:**
  - RTK: `rtk gain` per cell.
  - TokenMe: hook decision counts per cell.
  
  An arm whose mechanism never engaged is reported as such.
- **Exclusions:** none. Errors and timeouts count as failures.

## Round 2 (fixed before round 2 ran)

### What changed

- **TokenMe:** the digest level is the product default. `git diff` is
  digested only when the level is asked for explicitly. The `tokenme` arm
  runs the default level.
- **New competitor, squeez:** `claudioemmanuel/squeez` at `f2c6184`
  (v1.49.3), built from source. Its own `hooks/*.sh` are registered for
  PreToolUse, SessionStart and PostToolUse, with per-cell `HOME`,
  `USERPROFILE` and `SQUEEZ_DIR`.
- **New competitor, token-optimizer:** `alexgreensh/token-optimizer` at
  `bbf3b8c` (v5.13.73).
  - **Real-command comparison only.** It is scored through its own Bash
    compressor, `bash_compress.compress`, called in-process.
  - **No agentic sessions.** In the round-2 smoke test its SessionStart
    health step wrote the real `~/.claude/settings.json`, despite per-cell
    `HOME`, `USERPROFILE` and `CLAUDE_CONFIG_DIR`. That file was restored
    from a hash-verified copy, and the arm is disabled.
- **4 bulky-output tasks:** `tasks_bulky.py` adds t9 to t12. The prompt
  names the command, so the full output reaches the model.

### Design

- 6 arms (baseline, tokenme, rtk, squeez, ponytail, caveman) × 12 tasks ×
  k = 3, so 216 sessions.
- Fresh output directory; round-1 cells are not reused.
- Same decision rule as round 1, with one addition: an arm whose mechanism
  never fired cannot be labelled "saves".
- The real-command comparison adds the squeez and token-optimizer arms.

### Analysis split

- **Bulky family:** tasks t9 to t12, reported separately.
- **Round-1 families:** reported as before.

## Round 3 (fixed before round 3 ran)

### What changed in TokenMe since round 2

Both changes answer gaps that round 2 found.

- **Failing output is compressed too.**
  - What it is: an opt-in PreToolUse wrapper, `--compress-pre` with
    `TOKENME_COMPRESS_PRE=1`.
  - What it wraps: plain pytest or cargo test runs, including Claude Code's
    own `cd "<dir>" && ... 2>&1` frame.
  - It never returns a `permissionDecision`.
  - The arm is `tokenme_pre`.
- **The secret gate's `key_value` class is narrower.**
  - The key word must be a whole identifier part: `tiktoken` and `tokenme`
    no longer match.
  - Every credential key in the tests is still flagged.

### Design

- 4 arms (baseline, tokenme_pre, rtk, squeez) × the 4 bulky tasks t9 to t12
  × k = 3, so 48 sessions, in a fresh output directory.
- ponytail and caveman are left out, because round 2 found no compression
  effect from them on these tasks.
- The real-command comparison is rerun with all five tool arms.

### Caveat

These fixes were made after round 2 showed the gaps, so round 3 is post-hoc
for TokenMe on these 4 tasks. Only a fresh, sealed task set can confirm it.

## Round 4 (fixed before round 4 ran)

### What changed in TokenMe since round 3

- **Secret gate per line:** a secret-shaped string no longer refuses the
  whole output. Its line is shown and never elided, and the recall store
  only gets raw with that line masked. A private-key block still refuses.
- **git diff overview:** a diff over the host's inline cap (30,000 chars)
  gets a digest at the default level: every changed path with exact +/-
  counts, then hunks and changed lines up to a budget.
- **New kind `diagnostics`:** tsc, eslint, mypy, pyright, ruff, flake8 and
  pylint output, per file, with repeats collapsed.
- **Wrapper scope:** also test runners (go test, jest, vitest, npm test) and
  compiler/linter checks; stderr streams.
- **Spill (opt-in, measured here):** `TOKENME_COMPRESS_SPILL=1` lets the
  hook replace an output over the inline cap with a digest that fits.

### Task pack, sealed

`benchmark/h2h_claude/tasks_r4.py`, sha256
`d74d536ad7844693e375197d8b90c7b335d7984971120255097d5fac20e3fb23`.

- **Author:** a subagent with a fresh context. It read only `tasks.py` and
  `tasks_bulky.py` for the format, and none of TokenMe's compressor code,
  reports or results.
- **Not independent:** it is the same model as the TokenMe side, so the pack
  is fresh and blind to the code, but this is still not an independent
  corpus.
- **Tasks (5):** r4_diff_big (git diff, about 70k chars), r4_mypy, r4_ruff,
  r4_pytest_fail and r4_rg_config (one line holds a fake AWS key).

### Design

- **Arms:**
  - baseline;
  - tokenme_r4: compress hook, wrapper, spill;
  - rtk;
  - squeez;
  - ponytail;
  - caveman.
- **Replicates:** k = 3, so 6 × 5 × 3 = 90 sessions.
- **Metrics and decision rule:** as in round 1.
- **CI:** over 5 tasks, so it is exploratory.

## Round 4b (fixed before round 4b ran, post-hoc)

Round 4b reruns the two round-4 tasks on which TokenMe never acted. It is
post-hoc by design: the pytest fix was made after looking at round 4.

- **What changed in TokenMe since round 4:** a failing `pytest -q` run is
  now recognised. Nothing else in the compressor changed.
- **Tasks (2):** r4_pytest_fail and r4_diff_big, from the same sealed pack
  (sha256 unchanged).
- **Arms:** baseline and tokenme_r4, with the same setup as round 4.
- **Replicates:** k = 3, so 2 × 2 × 3 = 12 sessions.
- **What is recorded:**
  - for r4_pytest_fail, whether the wrapper now compresses the output, and
    Δ cost;
  - for r4_diff_big, whether the model ever runs a bare `git diff`. If it
    pipes into `grep` or `awk` again, the output stays untouched by design.
- **Status:** exploratory and post-hoc. It replaces no round-4 number.
  It ran on 2026-12-06; results are in `REPORT.md`.
