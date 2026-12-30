# Compressor dev-corpus regression check (P3-2)

`dev_eval.py` runs `tokenme.compress` (every kind enabled) over the 64
fixtures in `manifest.json` and checks each fixture's `must_keep` anchors,
idempotence, determinism and recall round trips. `prototype_reference.json`
holds the clean-room prototype's per-fixture o200k counts on the same corpus.

Only the `BENCH` root ships in this repository. The other roots are local
captures from the clean-room dissection; point at them with `--root
NAME=PATH` or `TOKENME_DEV_<NAME>`.

This is a regression check against the prototype, on the corpus its
thresholds were tuned on. It is not evidence of generalisation and not a
claim. The offline gate is P3-4.

## Last local run (2026-11-07, Python 3.13, tiktoken o200k_base)

`dev_results.json`: all 64 fixtures were present. Anchors kept: 4838 of 4838.
Every output was idempotent and deterministic, and every recall round trip
was byte-exact.

**The saved% gate is missed.** Overall saving was 65.90%, against the
prototype's 67.6%: -1.70pp, outside the specified 1pp tolerance, and
`dev_eval.py --check` exits 1 for it. The gap comes from the P3-3
redactor's entropy rule, which refuses three fixtures that hold truly
random strings (a base64 blob in two rtk hook captures, and Claude session
URLs in a caveman git log); the prototype compressed two of them. As a
diagnostic only, the other 61 fixtures save 68.87% against 68.91% for the
prototype (-0.05pp). That subset figure explains the miss; it does not
replace the gate. Re-run on 2026-11-07 after the review fixes to the
redactor (Authorization/Bearer and keyed-hex classes): the figures are
unchanged.
