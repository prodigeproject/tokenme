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
