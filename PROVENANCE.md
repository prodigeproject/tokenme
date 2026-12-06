# Provenance of the compressor

`tokenme/compress/` (with `tokenme/redact.py`, `tokenme/cmdline.py` and
`tokenme/coexist.py`) is clean-room code written for TokenMe.

## Lineage

1. **Prototype.** `bench/_cleanroom/proto/tokenme_compress.py` and its tests
   were written from scratch for TokenMe. They are kept unchanged as the
   reference (`bench/_cleanroom/SHA256SUMS`).
2. **Library (P3-2).** The prototype was split into `dispatch.py`, `gates.py`,
   `result.py`, `patterns.py` and one module per kind under `kinds/`. The
   changes were: host-aware exit inference, failure mode, foreign-marker
   passthrough, recounted diff hunks that `git apply` accepts, and opt-in log
   and generic kinds. The hard-coded checkout path (`_DEFAULT_TOKENME_SRC`)
   was removed. The prototype's 57 tests were ported to
   `tests/compress/test_proto_port.py`.
3. **Recall store and redactor (P3-3).** `recall.py` and `redact.py` are new
   code. They are written against the P3-3 specification, not ported from
   another product.

## What other products contributed

Only observed behaviour and ideas, never code, regular expressions or text:

| Product | Licence | Used as |
|---|---|---|
| token-optimizer | PolyForm Noncommercial | idea only: redact before anything is persisted; observed failure modes (a failing test run compressed under a masked exit) used as test cases |
| rtk (engine and proxy) | BUSL | idea only: a command rewritten to `rtk ...` is another product's transform; TokenMe leaves it alone |
| squeez | see its repository | observed output header, used to detect and skip its output (`tokenme/coexist.py`) |
| caveman | see its repository | observed behaviour only |

The dev corpus captures of these tools' outputs (`benchmark/compress_dev/`,
roots other than `BENCH`) stay on the developer's machine and are not
distributed.

## Checks

- `bench/provenance/scan.py --snapshots DIR` reports every span of 12 or more
  code tokens that the files above share with pinned local snapshots of these
  products, outside the reviewed allowlist `bench/provenance/allowlist.txt`.
  **Status: not executed.** No pinned snapshots exist on the development
  machine. Only the scanner is tested, on synthetic snapshots.
- Every pull request that touches these files carries the clean-room
  attestation in `.github/pull_request_template.md`.
- See also `NOTICE-cleanroom.md`.
