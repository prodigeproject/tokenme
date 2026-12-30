# router_heldout.jsonl (P1-6)

46 routing tickets: 25 English and 21 non-English (5 Indonesian, 4 each of
Spanish, Portuguese, German and French); 20 are labelled high-stakes. Each
line has `id`, `lang`, `text` and `expect` (`high_stakes`, `task_mode`,
`code`). `router_heldout.sha256` seals the exact bytes, and
tests/test_router.py fails if the file changes.

**Provenance: provisional, not independent.** The plan requires at least 40
tickets written by the independent author (IA, see docs/CHARTER.md) and
sealed in a commit before any router edit. This set was written by the
implementing agent in the same working session, after reading router v4
and before editing it, and it was not committed first (no commits were
allowed in that pass). One router change was made after seeing its result
(Indonesian "buat", a generic "make", was dropped from the edit-verb list).
Treat its hit rates as a development check. Replace it with the IA's set,
sealed in its own commit, before quoting any router accuracy.

Gate used by the test: 0 high-stakes tickets rendered with a brief summary.
Per-mode hit rates are printed, not gated. Router v4 on this set gave
`summary_mode: brief` to 12 of the 20 high-stakes tickets; router v5 to 0.
