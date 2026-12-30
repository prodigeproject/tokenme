# Clean-room provenance scan

`scan.py` checks that the compressor (`tokenme/compress/`, `tokenme/redact.py`,
`tokenme/cmdline.py`, `tokenme/coexist.py`) shares no span of 12 or more code
tokens with other products' source, outside a reviewed allowlist. It is the
check behind the clean-room attestation in `PROVENANCE.md` and the pull
request template.

## Snapshots

The snapshots are local only. They are never downloaded by the script and
never committed. Their licences forbid redistribution or commercial reuse:
token-optimizer is PolyForm Noncommercial, and the rtk engine and proxy are
BUSL. Check each product out at a pinned commit into one directory, then
record the pins:

```
$SNAPDIR/
  SNAPSHOTS.json        {"rtk": {"commit": "<sha>", "licence": "BUSL-1.1"}, ...}
  token-optimizer/
  rtk/                  engine and proxy sources
  squeez/
  caveman/
```

Then run:

```
python bench/provenance/scan.py --snapshots $SNAPDIR --json scan.json
```

The exit code is 0 when there are no unallowed spans, 1 when there are, and 2
on a usage error, including a snapshot without a pin.

## Status

**Not executed.** No pinned snapshots exist on the development machine, so the
real scan has not run. Only the scanner itself is tested
(`tests/compress/test_provenance_scan.py`, on synthetic snapshots). The
allowlist is empty. The owner must run the scan before the first release that
ships `tokenme compress` and record the result here.
