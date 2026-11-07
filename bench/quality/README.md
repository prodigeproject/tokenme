# bench/quality/: quality-guard evaluation (P2-8, dev only)

Dev tooling; nothing here is imported by the `tokenme` package and nothing
makes network calls.

| path | what it is |
|---|---|
| `PREREG_QUALITY.md` | the keep / narrow / deprecate rule, declared before the comparator data |
| `dev/` | the 42 audited diffs: `labels.json`, `diffs/<id>.diff`, and `cases/<id>/{before,after}/` file pairs. Contaminated (the guard fixes were written after reading it) |
| `heldout/MANIFEST.sha256` | the seal of the IA's held-out corpus. Empty until the IA authors it; opened only at P3-8 |
| `baseline/quality_v010.py` | the frozen v0.1.0 guard, for the instrument self-test |
| `evallib.py` | corpus loading, confusion matrix, stubs, self-test |
| `compare.py` | runs bandit, ruff S rules and semgrep OSS if they are installed, and writes `results/comparators.json` |
| `decide.py` | applies the rule to the committed outputs; `--check` compares it with `docs/DECISIONS.md` |
| `evaluate.py` | P3-8: scores the guard in diff and pair mode against the declared release gate; `--write` regenerates `RESULTS.md` and `results/dev_p3_8.json`, `--check` fails when they are stale, `--heldout` refuses until the sealed corpus exists |
| `RESULTS.md` | generated P3-8 results: held-out not evaluated; dev corpus in-sample FP/FN per case |
| `results/` | committed outputs: `comparators.json` and `decision.json` |

## Provenance of `dev/`

The diffs and file pairs come from the independent audit's own generator
(2026-11-03, `verify-quality-guard`), with the auditor's labels. Each risky
case was then tagged `removed-safeguard` or `added-weakening` with a
category by the P2-8 implementer. `diffs/` are the auditor's files byte for
byte. `cases/` were regenerated from the same before/after strings, and
`difflib.unified_diff` of each pair reproduces the stored diff exactly.

## Run

```sh
python bench/quality/compare.py            # tools that are absent are recorded as not_run
python bench/quality/decide.py --out bench/quality/results/decision.json
python bench/quality/decide.py --check     # matches docs/DECISIONS.md?
python bench/quality/evaluate.py --write   # P3-8 dev scores -> RESULTS.md
```

bandit, ruff and semgrep are never installed by these scripts. Put them on
PATH (or set `TOKENME_BANDIT`, `TOKENME_RUFF`, `TOKENME_SEMGREP`), and point
`TOKENME_SEMGREP_RULES` at a local semgrep-rules checkout.
