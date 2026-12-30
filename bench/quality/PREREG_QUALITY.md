# PREREG_QUALITY: keep, narrow or deprecate the quality guard (P2-8)

Status: **declared**. The rule below is the one in the programme plan (item
P2-8), written on 2026-11-03 before the guard fixes or any comparator output
existed. This file transcribes it; it was added to the working tree in the
same change as `compare.py` and `decide.py`, and the first committed
comparator output came after it. Any change to the rule needs a new dated
section here and a note in `docs/DECISIONS.md`, and invalidates an earlier
outcome.

## Question

Is TokenMe's diff guard worth investing in, measured against free security
linters? Two separate parts:

1. **Added weakenings** (a new `verify=False`, `@csrf_exempt`, `shell=True`,
   f-string SQL, unverified JWT). The guard does not look for these at all.
2. **Removed safeguards** (validation, error handling, auth, rate limiting,
   tests or a guard condition removed). This is what the guard is for.

## Corpus

- **Dev corpus** (`dev/`): the 42 diffs the independent audit labelled
  (25 risky, 17 benign; 20 removed-safeguard and 5 added-weakening).
  It is contaminated: the guard fixes of P2-8 were written after reading it.
  It sizes the investment only.
- **Held-out corpus** (`heldout/`): authored by the independent author (IA),
  at least 80 diffs, at least 50 risky (8+ categories, 5+ languages, both
  kinds) and at least 30 benign. Its hashes go into `heldout/MANIFEST.sha256`,
  committed alone and before any further rule work. It is opened only at P3-8.
  Today the manifest is empty (no corpus authored).

Seal of the manifest as declared here (changing the manifest without a new
section here fails `tests/test_quality_dev.py`):

    MANIFEST.sha256 sha256: 9d89503fd77c0d5d425253f9e9035f554b7921cf39efcde8190be6889bec09c1

## Detectors

- `tokenme_guard`: `tokenme.quality.scan_diff` in this checkout, on `dev/diffs/<id>.diff`.
- `bandit` (Apache-2.0), default plugin set.
- `ruff` (MIT), `--select S` (the flake8-bandit port), `--isolated`.
- `semgrep` OSS with a local checkout of the public semgrep-rules repository
  (`TOKENME_SEMGREP_RULES`; the commit is recorded). No registry download.

Comparators are dev-only, never vendored and never runtime dependencies. They
scan each case's AFTER files, and only findings on AFTER lines inside the
3-line-context diff hunks count (the added or replaced lines plus the context
around each change).

Amendment (2026-11-07, after the first ruff data, before any decision): the
rule first counted only added or replaced AFTER lines. A pure deletion has
none, so every comparator scored 0% removed-recall by construction. The
window now includes diff context. Re-running ruff 0.15.12 under it changed
no case's flag (one extra S101 in benign B10). The versions and rule pins actually used are recorded in
`results/comparators.json`; the owner pins bandit, ruff and semgrep versions
and the semgrep-rules commit before the decision run, and records them here.

Pins used for the decision run (2026-11-08): bandit 1.8.6, ruff 0.15.12,
semgrep 1.184.0, semgrep-rules@16b9e6d45f10649f6a531ec4838ed9924372c3bc
(its language folders: compare.py `SEMGREP_LANG_DIRS`).

## Metrics

A case is flagged when the detector reports at least one finding for it.
Recall is over risky cases of one kind; FPR over the 17 benign cases.
"Combined" means flagged by any comparator that ran.

## Instrument self-test (must pass first, else the outcome is `invalid`)

- The frozen v0.1.0 guard (`baseline/quality_v010.py`) reproduces the audit:
  TP=10, FN=15, FP=8, TN=9.
- An always-flag stub scores recall 1.0 and FPR 1.0; a never-flag stub 0 and 0.

## Decision rule

- **(A)** If the comparators' combined recall on added-weakening dev diffs is
  at least 80%, TokenMe implements no added-weakening rules, and the docs
  recommend those tools.
- **(C)** Added-weakening rules are built only if that recall is below 80%.
- **(B)** If the fixed TokenMe guard's recall on removed-safeguard dev diffs
  is at least the best comparator's plus 20 pp, the guard is kept and its
  removal detection rebuilt (P3-8). Otherwise it is deprecated to
  "experimental removal lint" and investment stops.

Missing comparators: a part is decided only when no missing tool could change
it. More tools can only raise combined and best-comparator recall, so (A) and
"deprecate" can be decided early; (C) and "keep" need all three tools.
Otherwise the part is `pending`.

`python bench/quality/decide.py` applies this rule to the committed
`results/comparators.json`, and `--check` compares it with the outcome line
in `docs/DECISIONS.md`.
