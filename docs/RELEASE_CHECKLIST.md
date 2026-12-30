# Release checklist

Work through it top to bottom for every release, including release
candidates. Each item links to the job or command that proves it. Write
"not run" when something was not run. Never tick an item from memory.

## 0. Maintainer host hygiene (blocking)

Do this before any test or benchmark run on the maintainer machine whose
result will be reported.

1. `python scripts/hostcheck.py --assert-clean --out hostcheck.json`
   (read-only).
2. If it exits 1, fix the host yourself (TokenMe does not automate this):
   `py uninstall <tag>` for an interpreter installed under a temp or
   scratchpad directory, or `py install --refresh`. Then re-run step 1.
3. Record the date, the exit code and the `problems` list below. Keep the
   full JSON next to the release notes. It contains local paths, so do not
   commit it.

| Date | Exit | Problems | Recorded by |
|---|---|---|---|
| 2026-11-03 | 1 (not clean) | `-V:3.15` default interpreter lives under the audit scratchpad (`...\scratchpad\competitors\token-optimizer\Python\pythoncore-3.15-64\python.exe`) | P0-1 implementation run |

**The 2026-11-03 run is not clean.** The owner must run step 2 and record a
clean run here before Phase 1 benchmarks or tests on this machine count.

## 1. Tags and refs

- [ ] The `v0.1.0` tag exists. The regression-proof job compares against it
      (`git tag v0.1.0 <commit that shipped 0.1.0>`, then
      `git push origin v0.1.0`). Until the tag exists, the repository
      variable `REGRESSION_BASE_REF` can name the commit. On 2026-11-03,
      `python scripts/regression_proof.py --ref 8de6180` (main, still
      version 0.1.0) proved 20/20 tagged tests locally. CI has not run it.
- [ ] The version in `tokenme/__init__.py` matches `pyproject.toml` and the
      CHANGELOG heading.

## 2. CI (links to green runs)

- [ ] `ci.yml` is green on the release commit. Every gating cell passed, and
      the 3.8 cells print `sys.version_info[:2] == (3, 8)`.
- [ ] Any macOS 3.8/3.9 cell that could not be provisioned is listed in
      `docs/SUPPORT_POLICY.md` as "not provided by runner".
- [ ] `nightly.yml` has been green for 7 consecutive days. Its targeted
      mutation score is not below the recorded floor (repository variable
      `MUTATION_MIN_KILLED`), and the random score is not below
      `MUTATION_MIN_SCORE`. Raise the floors when the scores rise. Never
      lower them.
- [ ] The tiktoken cache (`tiktoken-bpe-v1`) is present. If not, run
      `seed-tiktoken-cache.yml` once.
- [ ] Third-party actions are pinned to commit SHAs on the release branch.

## 3. Local checks on the maintainer machine (Windows, Defender on)

- [ ] `python -m unittest discover -s tests` and `python -m tokenme selfcheck`
      pass under every interpreter you have (state which ones).
- [ ] `python scripts/lint_source.py` exits 0.
- [ ] `python scripts/bench_hooks.py --n 200 --k 3` passes its gate. Record
      the worst p95: ____ ms.
- [ ] `python tests/mutation/run_mutants.py --targeted` reports ____/18
      killed (v0.1.0 baseline: 4/18; Phase 1 exit requires 18/18).

## 4. Mutation score history

| Date | Commit | Targeted | Random (seed 0, n=60) | Where |
|---|---|---|---|---|
| (audit) | v0.1.0 | 4/18 | not run | codeAudit TM-30 |
| 2026-11-03 | p0-safety-floor (uncommitted) | 18/18 | n=60 not run; an n=12 seed-0 smoke killed 12/12 | local, Windows, Python 3.12; 17/18 in the full run, then `heuristic_len` killed after `test_tm30_heuristic_within_band_of_reference` was added. Not reproducible later: the runner's partial copy made the baseline fail (review finding) |
| 2026-11-06 | p0-safety-floor (uncommitted) | 18/18 (`--fast`); invariant mutants 4/4 with baseline | not run | local, Windows, Python 3.13, after the runner copied the full tree: unmutated baseline passed (151 s), a no-op mutant survived |

## 5. Publish

- [ ] CHANGELOG.md has an entry for every user-visible change.
- [ ] README and docs make no claim that lacks an evidence anchor.
- [ ] `python bench/report.py --sync --check` exits 0: the README benchmark
      block, the CLAIMS.md confirmatory rows, `hooks/hooks.json` and
      `tokenme/_defaults_generated.py` match `bench/results/c1/gates.json`
      (or the no-run baseline while it does not exist). No optimizer feature
      defaults on without a passed, prereg-hashed confirmatory gate (P4-3).
- [ ] `python scripts/release_gate.py --tag <tag> --open-blockers <n>` exits 0
      locally before the tag is pushed (the release workflow runs it again).

## 6. Staged release (P4-3)

The release workflow (`.github/workflows/release.yml`) publishes through PyPI
trusted publishing (OIDC, no API token). Its gate job runs
`scripts/release_gate.py`, which refuses to publish when claims_lint,
`benchmark/recompute.py --check CLAIMS.md`, the wheel-contents test
(`tests/test_plugin_package.py`, wheel build required) or
`tests/test_defaults_match_gates.py` fails, or the tag does not match the
package version.

One-time owner setup (not done):

- [ ] Trusted publishers on TestPyPI and PyPI for this repository, workflow
      `release.yml`, environments `testpypi` and `pypi`. Protect the `pypi`
      environment with a required reviewer.
- [ ] Labels `P0` and `P1` exist in the issue tracker; the gate counts the
      open ones.
- [ ] `pypa/gh-action-pypi-publish` is pinned to a commit SHA.

Per release:

1. **Candidate.** Bump the version to `X.Y.ZrcN` (pyproject.toml,
   `tokenme/__init__.py`, CHANGELOG heading) and push the annotated tag
   `vX.Y.ZrcN` (`git tag -a`; the gate refuses a lightweight candidate,
   whose only date is the commit's). The hyphen form `vX.Y.Z-rcN` is the
   protocol freeze tag of P3-9/P4-1, not a release: the workflow ignores it
   and the gate refuses it. The
   workflow publishes to TestPyPI, installs it into a clean venv on Linux,
   Windows and macOS (`python -m tokenme selfcheck`), then publishes the
   pre-release to PyPI. Point the plugin marketplace's `next` channel at
   the tag.
2. **Soak.** At least 7 days on the `next` channel. A new candidate restarts
   the clock.
3. **Final.** Tag `vX.Y.Z` on the newest candidate's commit and push it only
   when that candidate is 7 days old and no P0/P1 field issue is open; the
   gate refuses otherwise, and refuses a final tag on any other commit. Move the
   plugin's `stable` channel only after the PyPI job is green.
4. **Rollback.** [ROLLBACK.md](ROLLBACK.md) has the commands (kill switch,
   `tokenme unhook`, plugin disable, pin the previous line);
   `tests/test_rollback.py` runs its POSIX block on a fixture install.

| Tag | TestPyPI | 3-OS smoke | PyPI | `next` since | Final | Recorded by |
|---|---|---|---|---|---|---|
| (none yet) | not run | not run | not run | n/a | n/a | P4-3 implementation run: workflow written, never triggered |

## 7. Windows latency on a real machine (Defender on)

CI runners do not have the maintainer's Defender and indexing load. Before
each candidate, on the maintainer's Windows machine with real-time protection
on, run `python scripts/bench_hooks.py --n 200 --k 3` and, when compression
is wired, `python scripts/bench_compress_hook.py`, and record the worst p95.

| Date | Commit | Defender | bench_hooks worst p95 | bench_compress_hook worst p95 | SLO | Recorded by |
|---|---|---|---|---|---|---|
| (none yet) | | | not run | not run | 250 ms | |
