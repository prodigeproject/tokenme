# Digest level: exploratory measurement

The digest level is the default level of `tokenme compress`. It rewrites a
recognised output into a compact summary instead of eliding proven noise
only (`--level safe` or `TOKENME_COMPRESS_LEVEL=safe` selects the old
behaviour). The kinds it covers are git log, grep/rg, `ls -l`, pytest and
cargo test, plus git diff on an explicit `--level digest` only. Everything it drops comes back byte-exact
with `tokenme recall <id>`. Each kind has a facts extractor, written
separately from its renderer, that re-reads raw; if one fact is missing from
the digest, the safe level runs instead. If the safe rendering is shorter,
it wins. The compress hook stays behind the P3-4 gate. When the hook is
enabled it uses the default level too.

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
| tokenme, safe level | 31.76% | 31.76% | 0 |
| tokenme, digest level | 54.64% | 54.64% | 0 |

On all 14 items, the default (digest) level saves 13.04% with no lossy
item, against 8.49% for the safe level. It saved 20.8% when git diff was
still digested by default; a diff is now digested only on an explicit
`--level digest`. The rest is output no kind covers: tracebacks, logs, file
reads and prose. In this in-sample seed run, the gap to the 91% fact-only
ceiling comes from three items:
<!-- evidence: benchmark/compress_dev/digest_results.json#seed.summary.tokenme class=exploratory -->

- **rg.** The digest keeps the matched line text, de-indented and cut at
  80 characters. The seed's facts only test `file:line`, but dropping the
  text would remove what the reader needs.
- **git diff.** The diff is mostly additions, and a digest never drops
  `+`/`-` lines.
- **git status.** Too small to pass the net-win gate.

## Local captures (exploratory)

Since the stat-path fix, both levels keep every `git log --stat` path (the
safe level keeps the stat lines verbatim), which lowers their savings on
logs. These are 34 captures of read-only commands (git log, git log --stat, git
diff, git status, rg, ls -la) taken from four local repositories, plus a
small synthetic pytest and cargo project. No capture content or repository
name is stored, only per-item counts. The figures below are exploratory and
come from one machine.
<!-- evidence: benchmark/compress_dev/digest_results.json#captures.summary class=exploratory -->

| scope | items | safe saved | digest saved |
|---|---:|---:|---:|
| items under 20k tokens | 26 | 19.34% | 42.01% |
| all items | 34 | 0.77% | 2.15% |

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
