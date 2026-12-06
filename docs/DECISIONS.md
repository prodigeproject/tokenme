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

**Data** (`bench/quality/results/decision.json`, dev corpus, in-sample: the
guard fixes were written after reading these diffs, so the guard's numbers
are exploratory and optimistic). The instrument self-test passes: the frozen
v0.1.0 guard reproduces the audit's TP=10 FN=15 FP=8 TN=9, and the
always/never stubs score 1/1 and 0/0. Pins: bandit 1.8.6, ruff 0.15.12,
semgrep 1.184.0 with semgrep-rules@16b9e6d45f10649f6a531ec4838ed9924372c3bc
(its language folders; see below).
- Added weakenings (5 diffs): semgrep flags 100%, bandit and ruff 60% each;
  combined 100%.
  <!-- evidence: bench/quality/results/decision.json#combined_recall_added_pct class=exploratory -->
- Removed safeguards (20 diffs): the fixed guard flags 100.0%; every
  comparator 0.0%.
  <!-- evidence: bench/quality/results/decision.json#guard_recall_removed_pct class=exploratory -->
  <!-- evidence: bench/quality/results/decision.json#best_comparator_recall_removed_pct class=exploratory -->
- Benign (17 diffs): the fixed guard flags none; bandit and ruff flag one
  each (an `assert` in a new test), semgrep none.

P2-8 outcome (decide.py): weakening=A; removal=keep

**Decision: (A) and keep.** TokenMe builds no added-weakening rules; the docs
send that job to semgrep and bandit (docs/quality-guard.md). The removal
guard is kept as an advisory lint: it leads every comparator by far more
than 20 pp on removed safeguards, which linters scanning the remaining code
cannot see. Comparator findings count on the AFTER lines inside the
3-line-context diff hunks, so a pure deletion still gives a linter lines to
flag.

**Instrument fix before this decision.** The first full run recorded no
semgrep finding on any case: the checkout root also holds `.github/stale.yml`, semgrep
rejected it as an invalid rule and exited 7 with an empty result list, and
compare.py counted that as "no findings". compare.py now passes only the
checkout's language folders (`semgrep_configs()`) and raises on any exit
code other than 0/1. With that empty semgrep run, decide.py had returned
outcome C; added-weakening rules were drafted on that basis and removed
again when the corrected run returned A.

## P3-8: quality guard removal-detection rebuild

**Order.** The plan builds P3-8 only after P2-8 keeps or narrows the guard.
The rebuild was done before P2-8 was decided, on the owner's request; P2-8
has since returned "keep". It covers removals only and ships labelled
"advisory". No added-weakening rules exist: P2-8 returned outcome A
(tests/test_quality_scope.py enforces this).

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
