# PREREG-C1 (DRAFT, not registered)

This is a draft of the confirmatory pre-registration for sealed pack C. It is
not a prereg: `bench/prereg.py write` produces the registered prereg.json
and PREREG-<run>.md from a design file once every PENDING value below is
filled in, and that commit has to land before the first session. For C1 that is
`python bench/prereg.py freeze --design bench/prereg/c1.json` (P4-1): one
prereg per host and family plus the registered index
`bench/prereg/PREREG-C1.md`, refused until every PENDING here and in c1.json
is filled in, the tree is clean, tag v0.5.0-rc1 exists, the held-out seal was
committed once and pack C is still sealed. Pack C is unsealed after that commit;
`bench/runner.py --confirmatory` then checks it against the seal.

## Inputs from the A/A pilot (P2-7)

| input | claude-code | codex |
|---|---|---|
| pilot run | PENDING (not executed) | PENDING (not executed) |
| pilot valid (99% A/A CI contains 1.00, errored cells <= 10%) | PENDING | PENDING |
| cost per session (USD) | PENDING | PENDING |
| per-cell log SD | PENDING | PENDING |
| Beta concentration | PENDING | PENDING |

## Sizing (`bench/power.py --from-pilot`, seeded, deterministic)

| | claude-code | codex |
|---|---|---|
| n (tasks) | PENDING (48 or 60) | PENDING (48 or 60) |
| k (sessions per cell) | PENDING (3, 4 or 5) | PENDING (3, 4 or 5) |
| cost MDE after Holm (target <= 9%) | PENDING | PENDING |
| NI power at 7.5 pp (target >= 80%) | PENDING | PENDING |
| Holm family size (decision) | 3 | 1 |

Budget projection: planned cells x pilot mean cost x 1.3 = PENDING USD,
against the charter cap (PENDING: `bench/charter.json` is still a template).
Cut-order entries applied: PENDING.

Fixed in advance: if NI power is below 80% on a host, the achieved power is
recorded here, and an underpowered non-inferiority result cannot enable any
default on that host. Those features stay opt-in.

## Arms (bench/arms/*.toml)

- Claude Code decision family: `normal`, `normal_b`, `neutral_ctrl`, and at most
  three frozen candidates from `tm_c1`..`tm_c3` (P3-9 selection).
- Codex decision family: `normal`, `normal_b`, `neutral_ctrl`, one candidate.
- Descriptive family, on the seeded 24-task subset at k=3: `tm_hint_v01`
  (Codex) and `ponytail` and `rtk` (Claude Code). Each competitor arm is
  included only if its wiring activation reaches at least 90%. TokenMe arms
  need at least 99%.
- cc_compress: only if the P2-6 replay ceiling is at least 2% of session
  cost on at least 50 Claude Code pilot or dev transcripts. PENDING; see
  docs/DECISIONS.md.

## Container and environment

`bench/container/Dockerfile` image digest: PENDING (not built). Host CLI
versions and binary sha256: PENDING (`bench/prereg.py write --probe-binary`).

## Frozen candidates (P3-9)

Written by `python bench/select.py freeze bench/results/dev/report.json --prereg
bench/prereg/PREREG-C1.draft.md` after the dev selection is logged in
bench/DECISIONS.md. Tag `v0.5.0-rc1` freezes the rendered texts and thresholds
of the advanced candidates; the confirmatory arms must match these hashes
(`python bench/select.py verify-freeze --prereg <this file> --tag v0.5.0-rc1`).

<!-- P3-9 FREEZE BEGIN -->

PENDING: no dev run has been made, so nothing is frozen and tag v0.5.0-rc1
does not exist.

<!-- P3-9 FREEZE END -->
