## What and why

<!-- One paragraph: the change and the plan item or audit finding (P?-?, TM-??) it implements. -->

## Checks

- [ ] `python -m unittest discover -s tests` passes
- [ ] `python -m tokenme selfcheck` passes
- [ ] CHANGELOG.md has an entry for user-visible changes
- [ ] Any new file TokenMe writes is listed in docs/LOCAL_DATA.md

## Clean-room attestation

Required when this PR touches `tokenme/compress/`, `tokenme/redact.py`,
`tokenme/cmdline.py` or `tokenme/coexist.py` (see NOTICE-cleanroom.md and
PROVENANCE.md).

- [ ] I wrote this change myself. I did not copy or translate code, regular
      expressions or text from token-optimizer, the rtk engine or proxy,
      squeez or caveman, and I did not have their source open while writing it.
- [ ] Where I matched another product's behaviour, I worked only from its
      observable output or documentation, and I say so below.
- [ ] `python bench/provenance/scan.py --snapshots $SNAPDIR` reports no
      unallowed span, or I explain below why it could not be run.

Notes:
