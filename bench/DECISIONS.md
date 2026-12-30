# Dev selection log (P3-9)

This log records every dev run, every candidate and every rejection made on
dev pack D before the confirmatory run (P4-2). Everything in it is
**EXPLORATORY**: pack D is contaminated (the candidates were written with
its tasks in view), so no number here may be quoted as a saving or a quality
claim. Programme-level decisions stay in [docs/DECISIONS.md](../docs/DECISIONS.md).

Why this log exists: in the audited history, 6 TokenMe iterations ran on the
5-case pack and 3 v4 variants ran on the same day, and only the best one was
published. Here every dev attempt is accounted for, and the selection is a
script, not a choice made after looking.

## Rule (fixed before any dev run)

Source of truth: `RULE` in [bench/selection.py](selection.py), described in
[docs/policy-selection-rule.md](../docs/policy-selection-rule.md) (version 2).
Changing it changes the hash below, and `check-log` then fails until a new
version of the rule is logged here with its reason, before any further run.

<!-- select:rule sha256=222ce1b99b70afd82de97040eecf9589a6c1d329f600dc63ed62f6970989c9c6 -->

- Data: pack D (`bench/tasks/dev/pack.json`), the A/A pilot's 20 seeded,
  stratified tasks, k=2, ITT population.
- Claude Code arms: `cc_normal` (control), `cc_neutral` (neutral text N2,
  same SessionStart channel), `cc_C1`, `cc_C2`, `cc_C3`, and `cc_compress`
  only if the P3-4 offline gate passed and the P2-6 replay decision says
  "schedule". Codex arms: `cx_normal`, `cx_neutral` and 2 candidates (the 2
  lowest Claude Code ratios against neutral, or named in advance here).
- A candidate advances if its activation is not below the 99% KPI, its
  geometric-mean cost ratio against `*_neutral` (against the control for
  `cc_compress`, which has no neutral) is at most 0.97, and its solve rate
  is at most 5 pp below the control's.
- Per-host policy winner: among advancing policy candidates, the lowest
  geometric-mean cost ratio against the control; within 0.01 of the lowest,
  the shorter text (C1, then C2, then C3).
- Claude Code advances at most 3 (winner, `cc_compress`, winner+compress);
  Codex at most 1. If no policy advances on a host, the policy with the
  lowest ratio against neutral is named as the confirmatory run's
  null-expected check. That is an acceptable outcome: the confirmatory run
  then shows that the measurement-only release does no harm.
- Multiplicity is handled in P4-2 (Holm within each decision family), not
  here.

Known bias, declared in advance: one neutral text (N2, 473 chars) serves all
three candidates (C1 345, C2 508, C3 668 chars). Against N2, C1 carries a
little less injected text and C3 a little more. The texts are at most 150
tokens each, so the difference is small next to the 3% bar, but it leans
toward C1.

## How to add an entry

```sh
python bench/select.py design --host claude-code --model M --out bench/results/dev/design
python bench/runner.py --design bench/results/dev/design/dev-claude-code.design.json \
    --result-root bench/results/dev/claude-code --agent real --binary ...   # paid
python bench/select.py combine bench/results/dev/claude-code \
    --out bench/results/dev/report-cc.json
python bench/select.py design --host codex --model M --out bench/results/dev/design \
    --cc-report bench/results/dev/report-cc.json
python bench/runner.py --design .../dev-codex.design.json \
    --result-root bench/results/dev/codex --agent real --binary ...        # paid
python bench/ledger.py verify bench/results/dev
python bench/select.py combine bench/results/dev/claude-code bench/results/dev/codex \
    --out bench/results/dev/report.json
python bench/select.py log-entry bench/results/dev/report.json >> bench/DECISIONS.md
python bench/select.py check-log bench/DECISIONS.md
python bench/select.py freeze bench/results/dev/report.json \
    --prereg bench/prereg/PREREG-C1.draft.md
```

Every run that writes under `bench/results/dev/`, including an aborted or a
budget-stopped one, gets an entry. A rerun gets its own entry; the earlier
one stays. `check-log` fails when a result root, or any attempt in it, is
missing from this file (each `select:run` line pins the attempt count and
the hash-chain head), and when the logged advanced lists differ from what
`select.py` computes from `report.json`. For a host or root logged more
than once, the last line counts.

Freeze: after the entry, `freeze` writes the rendered policy text and
threshold hashes of the advanced candidates into
`bench/prereg/PREREG-C1.draft.md`. Tag `v0.5.0-rc1` is then cut on the
commit that holds both, and `python bench/select.py verify-freeze --prereg
bench/prereg/PREREG-C1.draft.md --tag v0.5.0-rc1` must exit 0.

## Entries

None yet. **No dev run has been made**: the arms need paid Claude Code and
Codex sessions and the owner's budget sign-off, and the A/A pilot (P2-7)
comes first. The tooling was exercised only on MOCK result roots in
`tests/bench/test_select.py`; those numbers say nothing about any host.

<!-- select:advanced host=claude-code ids=pending -->
<!-- select:advanced host=codex ids=pending -->
