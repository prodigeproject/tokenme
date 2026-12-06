# External review checklist (P4-4)

For a reviewer who is not on the TokenMe team: a competitor maintainer, an
independent benchmark author, or anyone else. Your notes are published
unedited as `bench/reviews/<YYYY-MM-DD>-<your-name>.md`. The maintainer may
answer in a separate `...-response.md` file, never inside yours. Tick what you
checked, leave the rest blank, and say what you did not have time for.

You do not need API keys. `sh bench/replicate.sh --analysis-only` (or
`bench\replicate.ps1 --analysis-only`) re-derives every published number.

## 1. Protocol

- [ ] The prereg (`bench/prereg/c1/<root>/prereg.json`, `bench/prereg/PREREG-C1.md`)
      was committed before the first session: `python bench/prereg.py timeline
      bench/results/c1/<root>` (raw roots only; on the published copy, compare
      `prereg_commit_utc` in `run-<id>.json` with the first `started_utc` in
      `attempts.jsonl` and with `git log` on the prereg).
- [ ] The primary endpoint, the decision family, the margins (`ni_solve_pp`,
      `harm_alarm_pp`), bootstrap B, seed and the Holm families in the prereg
      are the ones `report.json` used.
- [ ] Stopping, exclusion and retry rules (prereg `rules`) were followed:
      every planned cell has a terminal attempt, or the report says it is
      incomplete.
- [ ] The A/A check (`normal_b` vs `normal`) is valid and reported.
- [ ] The task pack was sealed by the independent author before any TokenMe
      arm ran (`bench/tasks/*.sha256`, `bench/attestations/`).
- [ ] Nothing in `bench/DECISIONS.md` or `docs/DECISIONS.md` shows a rule
      changed after data was seen.

## 2. Arm configurations

- [ ] Each competitor arm (`bench/arms/*.toml`) installs the shipped product
      at the pinned version, not a prompt imitation, configured as its own
      docs recommend. Name any setting you would change.
- [ ] The activation probes (`bench/arms/activation.py`) detect that your
      product actually engaged; check its activation rate in `report.json`
      (`activation`, `not_functional`).
- [ ] The control and neutral arms differ from the TokenMe arms only in the
      intervention (same model, effort, host version, container, budget).
- [ ] The length-matched neutral arm is a fair attribution control.

## 3. Data and analysis

- [ ] `sh bench/replicate.sh --analysis-only` reported MATCH for every report.
- [ ] `bench/ledger.py verify bench/results/c1/<root>` passes, and
      `REDACTION.json` explains every re-chained line.
- [ ] Costs follow the host's usage records and the pricing table named in
      `price_source`.
- [ ] The README and CLAIMS.md blocks say no more than `gates.json` and the
      reports support (`python bench/report.py --sync --check`).

## 4. Your notes

- What would you have done differently, and does it change a conclusion?
- Anything you could not check, and why.
- Conflicts of interest (for example, you maintain a compared product).

Notes go in the file as you write them. The maintainer does not edit,
shorten or reorder them.
