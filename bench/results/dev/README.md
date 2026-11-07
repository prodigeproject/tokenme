# bench/results/dev: P3-9 dev selection runs (EXPLORATORY)

Empty: **no dev run has been made.** The arms need paid sessions on both
hosts and the owner's budget sign-off, after the A/A pilot (P2-7).

Layout once runs exist:

| path | what |
|---|---|
| `design/` | `select.py design` output: `dev20.json` and one design per host (local only; regenerated deterministically from the rule) |
| `claude-code/`, `codex/` | one `bench/runner.py` result root per host (tracked: `attempts.jsonl`, `events.jsonl`, `run-*.json`; attempt directories stay local, see `.gitignore`) |
| `report-cc.json` | the Claude Code report the 2 Codex candidates are taken from |
| `report.json` | `select.py combine` over both roots, the input of `select.py` |

Every run here is EXPLORATORY and is logged in [bench/DECISIONS.md](../../DECISIONS.md).
Check before publishing anything that depends on it:

```sh
python bench/ledger.py verify bench/results/dev
python bench/select.py check-log bench/DECISIONS.md
python bench/select.py bench/results/dev/report.json
```

The attempts ledger holds usage and cost per cell, task ids and statuses,
no transcript text. Read it before committing, as for any result root.
