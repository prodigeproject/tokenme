# Decision log

Each entry says which rule was declared before the data, what the data is, and
what was decided. An entry marked **pending** has had no decision yet. Its
rule is fixed, and the entry is filled in when its data exists.

## P2-6: live compression arm (cc_compress)

**Rule, declared before any data.** P4-2 schedules the live cc_compress arm
only when the host-reachable replay ceiling is at least 2% of cache-aware
session cost, measured on at least 50 Claude Code pilot or dev transcripts.
Below 2%, the arm is dropped and the ceiling is published. Compression then
ships opt-in as "context relief", backed by offline evidence only. Any
cost-saving claim still needs P4-2 superiority. Exact-repeat dedup comes back
next cycle only if repeats are at least 1% of tool-output tokens. The
thrash nudge comes back only if identical-failure streaks occur in at least
5% of sessions.

**Data so far** ([bench/REPLAY_CEILING.md](../bench/REPLAY_CEILING.md) and
its JSON, generated 2026-11-07, offline, no model call):
- Claude Code: **0** pilot or dev transcripts, so the rule cannot be
  evaluated yet.
- Codex: 423 historic sessions (`benchmark/audit_10_case/runs_*`,
  gpt-5.6-luna, price row unverified). Codex cannot substitute tool output,
  so the ceiling under the host contract is **0** by construction. As an
  offline counterfactual only, the Claude Code rules applied to the same
  items give a ceiling of **0.58%** of session cost overall, and 1.33% on
  the `bash_rtk` stratum. Re-reads here are approximated from later
  model-produced items. This is not a Claude Code number and it does not
  feed the rule.
- Exact repeats are 0.002% of tool-output tokens (15 of 633,363). 0 of
  423 sessions had an identical-failure streak. Both are below their
  thresholds, so dedup and the nudge stay deferred.
- h2h corpus: the plan's "25.4% on the reachable subset" reproduces
  (25.37%, 10 items) only with the synthesis selection. That selection
  includes an exit-1 failure (`python_traceback`), a prose item and an
  item whose corpus file is missing. Under the replay's own rules the
  subset is 7 items and saves 35.70%. Neither is a held-out figure.
<!-- evidence: bench/REPLAY_CEILING.json#hosts.codex.offline_counterfactual.all.ceiling class=offline -->
<!-- evidence: bench/REPLAY_CEILING.json#decision.repeat_share class=offline -->
<!-- evidence: bench/REPLAY_CEILING.json#h2h.spec_rule.saving_pct class=offline -->
<!-- evidence: bench/REPLAY_CEILING.json#h2h.synthesis_selection.saving_pct class=offline -->

**Decision: pending.** First run the A/A pilot (P2-7) and the dev runs on
Claude Code, then `python bench/replay.py run <pilot and dev roots> --md
bench/REPLAY_CEILING.md --with-h2h` on at least 50 transcripts.

## P2-7: n, k and budget for the confirmatory run

**Rule, declared before any data.** Run the A/A pilot first: normal against
normal_b, on 20 dev tasks at k=3 per host, stamped EXPLORATORY. It counts
as valid only when, on each host, the 99% cluster-bootstrap CI of
normal_b/normal contains 1.00 and at most 10% of cells errored. Otherwise
the harness is fixed and the pilot rerun, and no confirmatory run is
scheduled.

`bench/power.py --from-pilot` then picks, per host, the smallest k in
{3, 4, 5}, and n in {48, 60}, that meets two targets after Holm: a cost MDE
of at most 9%, and 80% power for non-inferiority at the 7.5 pp margin.
The budget projection is planned cells x pilot mean cost x 1.3, and it must fit the charter caps. If it does not, the charter's cut order is
applied in order and the cuts are recorded here.

If no combination reaches 80% power for non-inferiority, the prereg records the power that
was achieved and declares in advance that an underpowered non-inferiority
result cannot enable any default. Those features stay opt-in.

**Data so far:** none. **No pilot has run.** That needs paid sessions on
both hosts (240 sessions) and the owner's budget sign-off. The charter caps
are still illustrative (`bench/charter.json` status `template`). The
planner, the measurement code and the sizing were exercised only on MOCK
result roots in `tests/bench/test_pilot.py`. Those numbers come from the mock
agent and must not size any run.

**Decision: pending.** After the pilot, run
`python bench/pilot/pilot.py measure <cc root> <codex root> --out bench/pilot`,
then `python bench/power.py --from-pilot bench/pilot/pilot.json --out
bench/pilot/sizing.json`. Copy the chosen n, k, budget and any cuts here and
into `bench/prereg/PREREG-C1.draft.md` before pack C is unsealed.

## P2-8: quality guard: keep, narrow or deprecate

**Rule, declared before any data** ([bench/quality/PREREG_QUALITY.md](../bench/quality/PREREG_QUALITY.md)).
On the 42 audited dev diffs: (A) if bandit, ruff S rules and semgrep OSS
together reach at least 80% recall on added-weakening diffs, TokenMe builds
no added-weakening rules and the docs recommend those tools; (C) otherwise
such rules may be built. (B) The fixed guard is kept, and its removal
detection rebuilt in P3-8, only if its recall on removed-safeguard diffs is
at least the best comparator's plus 20 pp; otherwise it is deprecated to
"experimental removal lint" and investment stops. A part with a missing
comparator stays pending unless no missing tool could change it.

**Data so far** (`bench/quality/results/decision.json`, dev corpus,
in-sample: the guard fixes were written after reading these diffs, so the
guard's numbers are exploratory and optimistic). The instrument self-test
passes: the frozen v0.1.0 guard reproduces the audit's TP=10 FN=15 FP=8
TN=9, and the always/never stubs score 1/1 and 0/0. Only ruff 0.15.12 ran;
bandit and semgrep are not installed here and were not run.
- Added weakenings (5 diffs): ruff flags 60.0%; combined is the same.
  <!-- evidence: bench/quality/results/decision.json#combined_recall_added_pct class=exploratory -->
- Removed safeguards (20 diffs): the fixed guard flags 100.0%, ruff 0.0%.
  <!-- evidence: bench/quality/results/decision.json#guard_recall_removed_pct class=exploratory -->
  <!-- evidence: bench/quality/results/decision.json#best_comparator_recall_removed_pct class=exploratory -->
- Benign (17 diffs): the fixed guard flags none; ruff flags one (S101, an
  `assert` in a new test).

P2-8 outcome (decide.py): weakening=pending; removal=pending (not run: bandit, semgrep)

**Decision: pending.** Install bandit and semgrep in a dev environment (not
the runtime), check out semgrep-rules at a pinned commit, record the pins in
PREREG_QUALITY.md, then run `python bench/quality/compare.py` and
`python bench/quality/decide.py --out bench/quality/results/decision.json`
and replace the outcome line above. With ruff alone, combined recall on
added weakenings is below 80%, so (A) is not yet met. The removal guard
leads ruff by more than 20 pp in-sample, but "keep" needs all three tools.
Comparator findings count on the AFTER lines inside the 3-line-context diff
hunks, so a pure deletion still gives a linter lines to flag (the first count
used changed lines only, which made comparator removed-recall zero by
construction). Under the wider window ruff still flags no removed-safeguard
diff, but it is a pattern linter scanning what is left after a removal, so
the gap measures a different job more than a better detector.

## P3-8: quality guard removal-detection rebuild

**Order.** The plan builds P3-8 only after P2-8 keeps or narrows the guard.
That part of P2-8 is still pending (bandit and semgrep not run), and the
rebuild was done anyway on the owner's request. It covers removals only and
ships labelled "advisory". If decide.py later returns "deprecate", the code
is frozen, docs/quality-guard.md states the deprecation with the measured
numbers, and investment stops. No added-weakening rules were built, because
outcome C is not recorded (tests/test_quality_scope.py enforces this).

**Release gate, declared before the held-out corpus exists** (plan item P3-8,
bench/quality/evaluate.py): on the sealed set of at least 80 diffs, k=1,
removed-safeguard recall at MEDIUM or above of at least 0.80 with a Wilson
lower bound (95 percent) of at least 0.65; benign FPR of at most 0.15 with a Wilson
upper bound of at most 0.30; no benign diff at HIGH; better than v0.1.0 by an
exact McNemar test on paired per-diff correctness, p < 0.01; mutation score
of at least 0.75 on quality*.py. A failed threshold ships the measured
numbers and keeps the "advisory heuristic" label. No token claim.

**Status: not evaluable.** heldout/MANIFEST.sha256 lists no files, so
`evaluate.py --heldout` refuses. The dev corpus results
(bench/quality/RESULTS.md) are in-sample: 20 of 20 removed-safeguard diffs
at MEDIUM or above and 0 of 17 benign diffs flagged, in both diff and pair
mode. Test removals were raised from LOW to MEDIUM after R19 missed the
MEDIUM bar on dev; the held-out set did not exist at that point.
<!-- evidence: bench/quality/results/dev_p3_8.json#modes.diff.removed_safeguard.flagged_medium_plus class=exploratory -->
<!-- evidence: bench/quality/results/dev_p3_8.json#modes.diff.benign.flagged_any class=exploratory -->

## P3-4: offline held-out gate for hook compression

**Rule, declared before any data.** The gate is computed on the
host-reachable subset of a sealed held-out corpus. The corpus must have at
least 60 items, at least 40 of them reachable, from at least 8 repositories
and at least 8 kinds, including Windows PowerShell runs and masked exits.
The independent author writes it, and its facts are committed before any
compressor runs. Counts are o200k, and k = 1 with determinism checked over
3 runs. The four conditions are listed in `bench/offline/summarize.py`:

- (a) full fact recall, 0 lossy items, and a rule-of-three bound of at
  most 7.5 percent;
- (b) 0 net-negative items;
- (c) a fact-safe saving of at least 15 percent, an item-bootstrap lower
  bound of at least 8 percent, and at least 10 percent without the largest
  item;
- (d) a one-sided exact Wilcoxon test against the best length-matched
  naive control at p < 0.05.

If any condition fails, the compressor stays CLI-only and the P3-5 hook
option is not exposed. A fix made after unsealing needs a fresh sealed
batch of at least 15 items.

**Data so far.** Only the h2h seed exists: 14 items written by the auditor,
7 of them reachable. The seed is not independent, and it is not a
confirmatory batch. `bench/offline/results/seed_h2h.md` scores it. On the
seed, TokenMe keeps every fact, and its reachable fact-safe saving is
34.41%. This is exploratory and in-sample: the prototype was tuned with
this corpus in view.
<!-- evidence: bench/offline/results/seed_h2h_summary.json#gate.fact_safe_saved_pct class=exploratory -->

**Decision: not evaluable.** The build flag `tokenme/data/offline_gate.json`
stays `passed: false`. Next step: the independent author delivers the
batch, then run `python bench/offline/score.py && python
bench/offline/summarize.py results/heldout.json --write-flag`.

## P3-7: compaction continuity (exploratory this cycle)

**Rule, declared before any data.** On the 6 dev long tasks x k=3, arms
cc_normal and cc_continuity (`TOKENME_CONTINUITY=1`), report the redundant
post-compaction re-reads (`bench/continuity/rereads.py`: a Read, `cat` or
`Get-Content` after a compaction boundary of a file read before it and not
edited since) and the cost, labelled EXPLORATORY. The default stays off
whatever the result. The confirmation on the sealed long suite (re-reads
down at least 30%, Wilcoxon p < 0.05, cost non-inferior) is next cycle's
first item. P3-7 is the first item in the cut order.

**Data so far.** None. No live session has run: the arms need paid Claude
Code sessions with `CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000`. Nobody has
checked yet whether the long tasks force a compaction (P2-2 caveat), or
whether the restored block survives in the post-compaction transcript.

**Decision: not evaluable.** The hooks ship opt-in only (`print-hooks
--continuity`), and nothing about the effect is claimed.

## P3-9: dev candidate selection and freeze

**Rule, declared before any data** ([docs/policy-selection-rule.md](policy-selection-rule.md)
version 2, `RULE` in `bench/selection.py`, hash logged in
[bench/DECISIONS.md](../bench/DECISIONS.md)). On dev pack D, 20 tasks x k=2,
EXPLORATORY: a candidate advances if its geometric-mean cost ratio against
its neutral arm is at most 0.97 and its solve rate is no more than 5 pp
below the control's. The per-host policy winner is the lowest cost ratio
against the control. At most 3 Claude Code candidates advance (winner,
cc_compress, winner+compress) and at most 1 Codex candidate. If none
advances, the best policy is still tested in P4-2 as a null-expected check.
Version 1 of the rule (10 tasks x k=3, median ratio with a sign test) was
replaced before any dev session ran.

**Data so far:** none. No dev run has been made: it needs paid sessions on
both hosts after the A/A pilot (P2-7). cc_compress is not scheduled, because
the P3-4 gate has not passed and the P2-6 decision is undecided. The tooling
was exercised only on MOCK result roots (`tests/bench/test_select.py`).

**Decision: pending.** Nothing is frozen, and tag `v0.5.0-rc1` does not exist.
Every dev run, candidate and rejection goes into bench/DECISIONS.md, and
`python bench/select.py check-log bench/DECISIONS.md` must exit 0 before the
freeze.

## P4-1 / P4-2: confirmatory freeze and run C1

**Rule, declared before any data.** `bench/prereg/c1.json` holds both hosts'
confirmatory designs (`c1-cc`, `c1-cx` decision families; `c1-cc-desc`,
`c1-cx-desc` descriptive). `python bench/prereg.py freeze` writes their
preregs and `bench/prereg/PREREG-C1.md` only from a clean tree with no
PENDING value, tag `v0.5.0-rc1` with a filled P3-9 freeze block, a signed
charter, a held-out seal committed exactly once, and pack C still sealed (the
runner checks the unsealed pack against the seal after the prereg commit). Every confirmatory prereg records the P4-2 decision rules
(`DECISION_RULES` in `bench/prereg.py`): cost CI upper bound below 1.00,
Holm-adjusted Wilcoxon p below 0.05 (family m <= 3 on Claude Code, m = 1 on
Codex), solve non-inferiority lower bound above -7.5 pp, no stratum at or
below -15 pp; A/A validity and activation KPIs as declared. The plugin bundle
hash now covers `tokenme/compress/`, so a one-byte change to a compressor
threshold refuses a confirmatory run like a policy-text change does.

**Data so far:** none. Nothing is frozen: the pilot, pack C, the charter, the
freeze tag and the dev selection do not exist. The tooling was exercised on
temp git repos with the MOCK agent only (`tests/bench/test_prereg_lock.py`).

**Decision: P4-2 not executed.** The exact commands are in
[bench/README.md](../bench/README.md) ("The confirmatory run C1"). The
Windows fidelity subset gets its own prereg after the `c1-cc` report, by the
rule recorded in `c1.json`.

## P4-3: gate-driven defaults

**Rule.** An optimizer feature (policy, compress, continuity) defaults on only
when `bench/results/c1/gates.json`, computed by `bench/report.py --gates` from
prereg-hashed confirmatory reports, says it passed; the policy needs one
candidate that passes on both hosts, and compression also needs the P3-4
offline gate. `bench/report.py --sync` writes `tokenme/_defaults_generated.py`,
the plugin `hooks/hooks.json` and the README and CLAIMS.md blocks from it;
`tests/test_defaults_match_gates.py` and the release gate fail on any
difference.

**Decision: every feature is off.** There is no gates.json, so the generated
defaults are the no-run baseline. A null result in P4-2 keeps it that way,
and v0.5.0 then ships measurement-first, which is a planned outcome.

## P4-4: replication and external review

**Rule.** A confirmatory claim needs an analysis-only replication by the
charter's second analyst (SA), who is not the maintainer: from a clean
checkout, `sh bench/replicate.sh --analysis-only` must regenerate every
published `bench/results/c1/<root>/report.json` (and `gates.json`) with
the same sha256 from the redacted data, and the SA records it in
`bench/REPLICATIONS.md` (`python bench/replicate.py check-log` exits 0).
Under the charter's independence fallback the entry says "reduced". Live
replication is encouraged, not blocking. External reviewers (a competitor
maintainer or an independent benchmark author) review the protocol and arm
configs against `bench/reviews/CHECKLIST.md`; their notes are published
unedited.

**Redaction and the ledger.** The published ledgers are re-chained only where
redaction changed a line; `REDACTION.json` maps each original line hash to
the new one, so the maintainer's private raw root can be checked against the
published copy. A ledger whose chain is already broken is refused, never
re-chained.

**Data so far:** none. P4-2 has not run, so nothing is published, no SA is
named in the charter and no reviewer has been invited. The kit was exercised
only on MOCK confirmatory runs in temp git repos
(`tests/bench/test_replicate.py`).
