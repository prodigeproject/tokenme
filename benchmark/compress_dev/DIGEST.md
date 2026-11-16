# Digest level: exploratory measurement

`tokenme compress --level digest` (or `TOKENME_COMPRESS_LEVEL=digest`)
rewrites a recognised output into a compact summary instead of eliding
proven noise only. The kinds it covers are git log, grep/rg, `ls -l`,
pytest, cargo test and git diff. Everything it drops comes back byte-exact
with `tokenme recall <id>`. Each kind has a facts extractor, written
separately from its renderer, that re-reads raw; if one fact is missing from
the digest, the safe level runs instead. If the safe rendering is shorter,
it wins. The level is off by default. It is not wired into any hook, and the
hook stays behind the P3-4 gate.

Reproduce: `python benchmark/compress_dev/digest_eval.py --captures DIR --out
benchmark/compress_dev/digest_results.json`. No model is called.

## h2h seed corpus (exploratory, in-sample)

This is the 14-item seed in `bench/offline/corpus_heldout`, with the same
fact checker as the P3-4 gate. It is in-sample: the digest was written after
these facts were known, so it is not evidence of generalisation. It is also
not a confirmatory batch, and the gate stays `not_evaluable`.
<!-- evidence: benchmark/compress_dev/digest_results.json#seed.summary class=exploratory -->

| arm (host-reachable items) | saved | fact-safe saved | lossy items |
|---|---:|---:|---:|
| tail-20 | 85.24% | 13.31% | 6 |
| tokenme, safe level | 33.88% | 33.88% | 0 |
| tokenme, digest level | 54.64% | 54.64% | 0 |

On all 14 items, the digest level saves 20.8% with no lossy item, against
8.89% for the safe level. The rest is output no kind covers: tracebacks,
logs, file reads and prose. In this in-sample seed run, the gap to the
91% fact-only ceiling comes from three items:
<!-- evidence: benchmark/compress_dev/digest_results.json#seed.summary.tokenme-digest class=exploratory -->

- **rg.** The digest keeps the matched line text, de-indented and cut at
  80 characters. The seed's facts only test `file:line`, but dropping the
  text would remove what the reader needs.
- **git diff.** The diff is mostly additions, and a digest never drops
  `+`/`-` lines.
- **git status.** Too small to pass the net-win gate.

## Local captures (exploratory)

These are 34 captures of read-only commands (git log, git log --stat, git
diff, git status, rg, ls -la) taken from four local repositories, plus a
small synthetic pytest and cargo project. No capture content or repository
name is stored, only per-item counts. The figures below are exploratory and
come from one machine.
<!-- evidence: benchmark/compress_dev/digest_results.json#captures.summary class=exploratory -->

| scope | items | safe saved | digest saved |
|---|---:|---:|---:|
| items under 20k tokens | 26 | 29.37% | 46.08% |
| all items | 34 | 2.43% | 3.13% |

The "all items" row (exploratory) is dominated by large diffs and rg runs
that the secret gate refused. The redactor's `key_value` class matches source lines such as
`token = ...`, so both levels show those outputs raw. This is fail-closed by
design. Narrowing that class is a separate, security-reviewed change.
<!-- evidence: benchmark/compress_dev/digest_results.json#captures.items class=exploratory -->

## What would count

This needs a sealed, independent held-out batch scored by
`bench/offline/score.py` with the `tokenme-digest` arm, the same batch the
P3-4 gate needs (see `bench/offline/README.md`). It also needs a paid
provider run that checks the model still finishes its tasks when it sees
digests. Until both exist, no saving is claimed for the digest level.
