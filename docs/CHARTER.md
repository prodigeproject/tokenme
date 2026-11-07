# Programme charter (template)

Status: **template, not signed.** Names, contacts and the real budget are
placeholders (`<...>`) for the owner to fill in. Nothing here names a person.
The machine-readable copy is [`bench/charter.json`](../bench/charter.json),
validated against [`bench/charter.schema.json`](../bench/charter.schema.json)
by `tests/bench/test_charter.py`. Until `status` is `signed`, no TokenMe
result may be called confirmatory.

## Why this exists

Every public TokenMe number so far is exploratory and in-sample (see
[CLAIMS.md](../CLAIMS.md)): the maintainer wrote the tickets, tuned the policy
on them and measured the result. A confirmatory benchmark needs tasks written
by someone who has not seen the policy, an analysis checked by a second
person, and a spending limit fixed in advance.

## Roles

| Role | Holder | Effort | Duties |
|---|---|---|---|
| Maintainer | `<MAINTAINER_NAME>` | programme owner | Sets the budget cap and per-host caps, approves the cut order, never sees the sealed pack before the confirmatory run. |
| E1, runtime engineer | `<E1_NAME>` | phases 1-3 | Runtime package, hooks, plugin packaging. |
| E2, benchmark and analysis engineer | `<E2_NAME>` | phases 2-4 | Harness, statistics package, pre-registration, reports. |
| IA, independent author | `<INDEPENDENT_AUTHOR_NAME>` | about 25 person-days, weeks 2-9 | Writes the sealed task pack, the held-out corpora and the router tickets. Signs the attestation. |
| SA, second analyst | `<SECOND_ANALYST_NAME>` | about 3 days in phase 4 | Re-runs the pre-registered analysis from the raw data without the maintainer. |

IA and SA must be people other than the maintainer. E1 and E2 may be the
maintainer.

## Independence

- IA signs [`bench/attestations/IA_ATTESTATION.md`](../bench/attestations/IA_ATTESTATION.md)
  before writing: they have never read `tokenme/router.py`, `tokenme/prompt.py`,
  the policy text or the `compress/` source.
- IA publishes the sealed pack's sha256 before any TokenMe arm runs on it.
- SA receives the raw run directories and the pre-registration, not the
  maintainer's analysis. The minimum bar (P4-4) is an analysis-only
  replication of the published, redacted data with `sh bench/replicate.sh
  --analysis-only`, recorded in [`bench/REPLICATIONS.md`](../bench/REPLICATIONS.md).
- **Fallback.** If no such person is available, a separate agent session with
  no repository access writes the pack or re-runs the analysis. This is
  disclosed in every report header, `independence_fallback.in_use` is set to
  `true`, and the results are labelled "reduced independence".

## Budget

- `budget_usd_cap`: set by the owner for the whole programme. The template
  value, $1,500, is illustrative only.
- Per-host caps (illustrative): Claude Code $800, Codex $600. The rest of the
  cap is reserve for reruns.
- `spent_usd` is updated after every paid batch. The benchmark runner (P2-1)
  must refuse `--confirmatory` when `bench/charter.json` is missing, still a
  template, or the cap is exhausted.

### Cut order

When the remaining budget cannot cover the plan, cut in this order:

1. Drop exploratory smoke replicates beyond one session per cell.
2. Drop competitor arms beyond one shipped product per mechanism.
3. Run the confirmatory pack on one host only, and say so in the report.
4. Reduce confirmatory sessions per cell from five to three, never below three.
5. Stop: publish no confirmatory claim, and say so.

## Clean-room asset preservation

The clean-room compressor prototype and the offline head-to-head harness are
TokenMe's own clean-room code and data. They are dev-only and never shipped in
the runtime package. They were copied out of a temporary audit session
scratchpad into `bench/_cleanroom/` before that scratchpad is deleted:

| Path | Origin | What it is |
|---|---|---|
| `proto/tokenme_compress.py` | audit scratchpad `proto/` | clean-room Bash-output compressor prototype |
| `proto/test_tokenme_compress.py` | audit scratchpad `proto/` | its 57 unit tests |
| `proto/dev_manifest.json`, `proto/dev_eval.py` | audit scratchpad `proto/` | dev corpus manifest and evaluator |
| `h2h/score.py`, `h2h/summarize.py`, `h2h/adapt.py`, `h2h/make_corpus.py` | audit scratchpad `h2h/` | offline head-to-head harness |
| `h2h/corpus/` | audit scratchpad `h2h/corpus/` | held-out tool-output corpus |
| `h2h/results_final.json`, `h2h/summary_results_final.json` | audit scratchpad `h2h/` | recorded offline results |

Checks:

```bash
(cd bench/_cleanroom && sha256sum -c SHA256SUMS)
TOKENME_SRC="$PWD" TOKENME_HOME="$(mktemp -d)" python -I bench/_cleanroom/proto/test_tokenme_compress.py
```

Run both lines from the repository root. Set `TOKENME_HOME` to a temporary directory, because the prototype
otherwise keeps its recall store in `proto/home`. Licence hygiene: nothing in
`bench/_cleanroom/` may contain code, regexes or text from token-optimizer
(PolyForm Noncommercial) or the rtk engine or proxy (BUSL-1.1).

Still owner actions: create the `cleanroom/proto` branch with these files, and
add a `PROVENANCE.md` inside `bench/_cleanroom/` (this charter carries the
provenance notes until then, so the directory and its checksums stay as
copied).

## Sign-off

| Role | Name | Signature | Date |
|---|---|---|---|
| Maintainer | `<MAINTAINER_NAME>` | `<SIGNATURE>` | `<YYYY-MM-DD>` |
| IA | `<INDEPENDENT_AUTHOR_NAME>` | `<SIGNATURE>` | `<YYYY-MM-DD>` |
| SA | `<SECOND_ANALYST_NAME>` | `<SIGNATURE>` | `<YYYY-MM-DD>` |
