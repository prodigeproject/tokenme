# Policy selection rule

## Version 2 (2026-11-07, in force)

Version 2 replaces version 1 (below) before any dev session ran, so no dev
result could have shaped it. It brings the rule in line with the programme
plan's P3-9 item, which sizes the dev run and the thresholds differently.
The executable form is `RULE` in `bench/selection.py`. Its sha256 is recorded
in `bench/DECISIONS.md`, and `python bench/select.py check-log` fails if the
two differ. A further change needs a version 3 here, a CHANGELOG note, a new
hash in the log and a fresh dev run.

- **Data.** Dev pack D (`bench/tasks/dev/pack.json`), the 20 tasks that the
  A/A pilot picks (seeded, stratified), k=2, stamped EXPLORATORY. Cost is
  the host-reported, cache-aware session cost (injection overhead
  included). Quality is the scorer's solved flag. The population is ITT.
- **Arms.** Claude Code: `cc_normal`, `cc_neutral` (N2 on the same
  SessionStart channel), `cc_C1`, `cc_C2`, `cc_C3`. `cc_compress` is added
  only if the P3-4 offline gate passed and the P2-6 replay decision says
  "schedule". Codex: `cx_normal`, `cx_neutral`, and the 2 candidates with
  the lowest Claude Code ratio against neutral.
- **Advance.** A candidate advances when all three hold:
  - its activation is not below the 99% KPI;
  - its dev geometric-mean cost ratio is at most 0.97, measured against its
    neutral arm (against the control for `cc_compress`);
  - its solve rate is at most 5 pp below the control's.
- **Winner.** The per-host policy winner is the advancing policy with the
  lowest geometric-mean cost ratio against the control. Within 0.01 of the
  lowest, the shorter text wins.
- **Cap.** Claude Code advances at most 3: the winner, `cc_compress`, and
  winner+compress. Codex advances at most 1.
- **No winner.** If nothing advances on a host, the policy with the lowest
  ratio against neutral is named as the confirmatory run's null-expected
  check.
- **Multiplicity.** It is handled in P4-2, with Holm within each decision
  family.
- **Freeze.** The rendered texts and thresholds of the advanced candidates
  are hashed into `bench/prereg/PREREG-C1.draft.md` and frozen by tag
  `v0.5.0-rc1`.

What changed from version 1, and why:

| | version 1 | version 2 |
|---|---|---|
| dev set | 10 tasks x k=3 | 20 tasks x k=2 (plan P3-9) |
| cost test | median paired ratio < 1 and sign test p < 0.05 | geometric-mean ratio <= 0.97 vs neutral, no test (Holm in P4-2) |
| quality | at most 1 fewer pass than off | at most 5 pp below the control |
| result | at most 1 candidate | at most 3 on Claude Code, 1 on Codex |

A dev-set significance test on 20 tasks would mostly measure noise, and the
selection is exploratory. The confirmatory test belongs to P4-2.

## Version 1 (2026-11-06, superseded, never executed)

This rule was fixed on 2026-11-06, before any session ran with a policy v2
candidate. It is executed in P3-9 on the dev task set. It must not be changed
after the first dev result is seen; a change needs a new version of this file,
a note in CHANGELOG.md and a fresh dev run.

### What is being chosen

At most one of the candidates in `tokenme/policy.py`:

| Id | Content |
|---|---|
| C1 | scope: do exactly what was asked, keep validation, security and exact identifiers, run one focused check, say so when the request is ambiguous or risky |
| C2 | C1 plus turn economy: batched reads, targeted ranges, no re-reads, bounded command output |
| C3 | C2 plus a result-first, terse final reply that expands for security, failure or ambiguity |

"None" is a valid outcome. Injection stays off by default at v0.2.0 whatever
this rule selects; turning it on by default is decided only by the P4-2
decision-family gate.

### Arms

All arms run the same host build, the same dev tasks and the same hook
wiring. Only `TOKENME_POLICY` differs:

- `off`: no injection (the hooks are installed and print nothing);
- `neutral_ctrl`: N1, N2 or N3, the neutral text length-matched to the
  candidate it is compared with, delivered through the same hook with the
  same marker form;
- `C1`, `C2`, `C3`.

### Data

- Dev set: 10 tasks, k=3 sessions per task and arm, on each of the 2 hosts
  (Claude Code, Codex). The dev tasks are not the held-out tasks of P4-2.
- Cost endpoint: the host-reported usage of each session (the ledger for
  Claude Code, PostModelRequest usage for Codex), priced with
  `tokenme/data/price_table.json`. The injection overhead is part of this
  cost; it is not subtracted.
- Quality: each task's own acceptance check (pass or fail), run by the
  harness, not by the policy.

### Rule

1. **Activation first.** A candidate whose marker does not appear exactly
   once at session start and once after a forced compaction in at least 59
   of the 60 smoke sessions is out.
2. **Quality floor.** A candidate is out if, summed over the dev set, it
   passes fewer task acceptance checks than `off` minus one.
3. **Cost.** For each remaining candidate, take the per-task median over k of
   the session cost, then the paired ratio candidate / `off` per task and
   host, then the median of those 20 ratios. A candidate is eligible only if
   that median is below 1 and the paired sign test against `off` has
   p < 0.05 (two-sided, exact binomial).
4. **Attribution.** An eligible candidate must also beat its own
   `neutral_ctrl` text on the same paired median, with the same test. If it
   does not, the effect is not attributed to the content and the candidate
   may be kept only as "no worse than a neutral reminder"; no content claim
   is made.
5. **Choice.** Among the candidates that pass 1 to 4, pick the lowest median
   ratio. On a tie (medians within 0.01) pick the shorter text (C1 before C2
   before C3). If none passes, the result is "none".

### Reporting

The result is reported with the arm-level numbers, the paired ratios, both
p-values and every excluded candidate with its reason, as `exploratory`
(dev-set, in-sample) evidence in CLAIMS.md. It is not a saving claim: any
claim of a saving needs the P4-2 confirmatory run on held-out tasks.
