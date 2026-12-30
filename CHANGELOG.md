# Changelog

## Unreleased

### Added (after round 4)

- **`bench/offline/AUTHOR_BRIEF.md`.** A standalone brief for the
  independent author of the P3-4 batch. It covers who qualifies, what to
  deliver, and each step from capture to sealed commit.
- **Round 4b: post-hoc rerun of r4_pytest_fail and r4_diff_big** (12
  sessions, exploratory). It was pre-registered in
  `benchmark/h2h_claude/PROTOCOL.md`, and all checks passed.
  - On failing `pytest -q`, the wrapper cut the output from 8,435 to 2,073
    chars, and cost fell 15.7%.
  - On the diff task the model again always piped `git diff` into `grep`,
    so TokenMe did not act (+23.9%, noise).
  - Results are in `benchmark/h2h_claude/results/agentic_r4b.json`.

### Fixed (after round 4)

- **Large diffs could miss the hook's 200 ms deadline.** compress() ran the
  secret scan up to three times on the same text (digest level, safe level,
  recall store). It now runs once, plus once on the masked text when a
  secret is found. The store still scans anything that is not exactly the
  text already found clean. A miss was always safe: the raw output passed
  through.
- **Benchmark tests failed on Python 3.8.** Tests of the 3.10+ and 3.11+
  bench tooling now skip on older versions.

### Changed (after round 4)

- **Docs: output piped into a content filter stays raw, by design.** Output
  piped into `grep`, `awk` or `sed` is passed through untouched.
  Compressing the left side first would change what the filter sees and so
  its answer. This is why TokenMe never acted on the round-4 diff task.
  Display pipes (`| head`, `| tail`, `| tee`) are still compressed.

### Added (round 4)

- **Diff overview for diffs over the host cap.** A `git diff` longer than
  30,000 chars is spilled to a file by Claude Code anyway. At the default
  level it now gets an overview that fits the cap:
  - every changed path with its exact +/- counts;
  - then hunk headers and changed lines, up to a fair share of the budget
    per file;
  - the rest one `tokenme recall` away.

  Smaller diffs are still digested only on an explicit `--level digest`.
- **New kind `diagnostics`.** It covers tsc (plain and `--pretty`), eslint
  (stylish), mypy, pyright, ruff (full and concise), flake8 and pylint, and
  is on by default.
  - **Safe level:** elides code frames.
  - **Digest:** groups diagnostics per file and collapses repeats of one
    code and message.
  - **Dispatch:** includes `npm run lint` / `typecheck` scripts.
  - **Tests:** `tests/compress/test_diagnostics.py`, with real ruff and mypy
    captures.
- **Opt-in spill replacement in the hook.** `TOKENME_COMPRESS_SPILL=1`
  lets the PostToolUse hook replace an output over the inline cap with a
  digest that fits. It is off by default until measured.
- **`bench/offline/capture.py`** drafts the confirmatory held-out batch for
  the independent author:
  - it runs a plan of commands in bash or PowerShell;
  - it writes items and a manifest with empty facts;
  - it never sets the IA role, writes facts or seals.

### Changed (round 4)

- **Gate 3 (secrets) works per line.** A secret-shaped string no longer
  refuses the whole output.
  - **Shown, never elided:** the line that holds it must be shown in the
    output, and every kind and digest keeps it.
  - **Never stored:** the recall store gets raw with that line replaced by
    a placeholder, so `tokenme recall` restores every elided line
    byte-exact and never returns the secret.
  - **Still refused whole:** a private-key block, secret lines on more than
    a quarter of the output, or `TOKENME_SECRET_GATE=whole`.
  - **Tests:** `tests/compress/test_secret_lines.py`.
- **The failing-output wrapper covers more commands.** It now also wraps
  test runners (go test, jest, vitest, npm/pnpm/yarn test) and
  compiler/linter checks (tsc, eslint, mypy, ruff, pyright, flake8,
  pylint).
  - **Narrow:** only a first program in `prewrap.WRAP_PROGRAMS` is wrapped,
    never a script path.
  - **stderr streams live.**
  - **Allow rules:** `print-hooks --compress --compress-pre` prints the
    allow rules that match the wrapped form.

### Fixed (round 4)

- **A failing `pytest -q` run was never compressed.** `-q` prints its
  counts bare after the short test summary, and the pytest kind treated the
  whole output as a format mismatch. Found by the sealed round-4 pack; the
  round-4 session numbers are from before the fix. Regression test in
  `tests/compress/test_digest.py`.

### Added

- **Compressor digest level (opt-in at first; the default since the
  change below).** `tokenme compress --level digest`
  (or `TOKENME_COMPRESS_LEVEL=digest`; library `compress(..., level=)`)
  rewrites git log, grep/rg, `ls -l`, pytest, cargo test and git diff output
  into a compact summary, new module `tokenme/compress/digest.py`.
  - The summary is always lossy and recall-backed, and it is only emitted
    once the raw bytes are stored.
  - Each kind's facts are re-extracted from raw by an extractor written
    separately from the renderer. A missing fact falls back to the safe
    level.
  - Of the two applied results, the shorter one is returned.
  - The secret, host-cap and net-win gates are unchanged.
  - It is off by default and not wired into any hook.
  - The new opt-in arm `tokenme-digest` in `bench/offline/score.py` is not
    part of `ARMS`, so it never enters the P3-4 gate.
  - Exploratory numbers are in `benchmark/compress_dev/DIGEST.md`.
  - Tests: `tests/compress/test_digest.py`.

### Added (round 3)

- **Failing test output is compressed too (opt-in).**
  - **Why:** Claude Code sends a failing Bash call on `PostToolUseFailure`,
    which no hook can rewrite.
  - **How:** `tokenme print-hooks --compress --compress-pre` adds a
    PreToolUse entry. With `TOKENME_COMPRESS_PRE=1` it routes a plain
    pytest or cargo test command, including Claude Code's
    `cd "<dir>" && ... 2>&1` frame, through `entry.py run --`
    (`tokenme/compress/prewrap.py`).
  - **What the wrapper does:** it runs the command, prints its stdout
    compressed at the default level, passes stderr through and keeps the exit
    code. Raw stays in the recall store.
  - **No approval:** the hook never returns a `permissionDecision`, so
    Claude Code's permission rules see the wrapped command.
  - **Still gated:** it stays behind the P3-4 gate.
  - **Security policy:** this is a reviewed, narrow exception to the P0-6
    invariants (`docs/THREAT_MODEL.md`). It is pinned by sensitivity tests
    and two seeded mutants.
  - **Tests:** `tests/compress/test_prewrap.py`.

### Changed

- **README shows the exploratory head-to-head (owner-approved exception).**
  - **What:** one section between `tokenme:exploratory-results` markers
    reports session cost and fact-keeping against RTK, squeez,
    token-optimizer, ponytail and caveman, with the quality checks.
  - **Lint rule:** `scripts/claims_lint.py` lets cost and token numbers in
    that one section use `class=exploratory` anchors. Outside it, README
    numbers still need a confirmatory anchor. A second section, a broken
    marker or a heading without "exploratory" is a finding.
  - **Tests:** `tests/test_claims.py`.
- **The secret gate's `key_value` class is narrower.**
  - **Before:** `tiktoken`, `tokenme`, `TOKENME_HOME` and `tokenizer`
    matched as a "token" key, as did a grep line `app/tokens.py:12:...` and
    an ARN part `...:secret:name`. These refused whole real `rg` and diff
    outputs.
  - **Now:** the key word must be a whole identifier part. `DB_PASSWORD`,
    `api_token`, `accessToken`, `slackToken` and a secret inside a grep line
    (`app/config.py:7:TOKEN=...`) are still flagged.
  - **Tests:** `tests/compress/test_redact.py`.
- **The compressor's default level is now `digest`** (was `safe`).
  - `--level safe` or `TOKENME_COMPRESS_LEVEL=safe` restores the old
    behaviour. An unknown level value means the default.
  - git diff is digested only on an explicit `--level digest`, because a
    digest is not a patch `git apply` accepts.
  - Harm tracking and auto-demotion key a digest result on its base kind,
    so a harmful `digest:pytest` demotes `pytest` at both levels.
  - The offline scorer's `tokenme` arm now runs the default level, with
    `tokenme-safe` as the reference arm.
  - The tests that pin the safe level's contracts run with
    `TOKENME_COMPRESS_LEVEL=safe`.
  - Exploratory evidence: `benchmark/h2h_claude/REPORT.md` (round 2). The
    compress hook itself stays behind the P3-4 gate.

### Fixed

- **`git log --stat` keeps every changed path.** The safe level used to
  elide stat file lines together with message bodies, and the digest level
  listed at most 12 paths per commit. Both were recallable but invisible to
  the model. Now the safe level keeps every stat line verbatim (new anchor
  class `stat_line`), and the digest lists every path and treats each one
  as a must-survive fact. Found by the head-to-head in
  `benchmark/h2h_claude/REPORT.md`.

### Retractions

This is a methodology upgrade: the published benchmark numbers are restated
with the values an independent audit recomputed from the raw provider JSONL.
[CLAIMS.md](CLAIMS.md) lists all 23 audited claims, their verdict
(reproduced, restated or withdrawn) and their source run. (P0-7)

- **Headline restated.** "15.81% fewer total tokens, 12.08% lower cost" was one
  in-sample batch (n=10, k=1, policy tuned on the same tickets). Its bootstrap
  95% CI is [-33.1%, +0.4%]: not significant (sign test p=0.754, Wilcoxon
  p=0.131). One outlier baseline cell gives 43% of the saving; the robust
  estimate is about -10% with a CI that includes 0. The README section is now
  "Benchmark status: exploratory, in-sample".
- **Competitor ranking withdrawn.** The Caveman, Ponytail and RTK arms were
  prompt-text imitations, not the shipped products, and RTK filtering never
  engaged. The README table is deleted.
- `LATEST_6_ARM_REPORT.md`: the cost interval was on the per-case scale; the
  aggregate interval is [-$0.00546, +$0.01100]. The README had left out this
  batch's TokenMe v2 (+19.70%) and v3 (+13.64%) rows, which the report keeps.
- `AUDIT_REPORT.md`: the published totals could not be reproduced from the raw
  files. The on-disk totals are Normal 836,810 and TokenMe 751,435 (-10.20%).
- `COMPACT_POLICY_REPORT.md` now names the real producing script (`run_v4.py`),
  the on-disk arm (`tokenme_v4`), the unreported third arm `tokenme_v3_before`
  (+2.12%) and the two unreported same-day variants. Its "keep the policy"
  decision is withdrawn.
- `benchmark_results.csv` moved to `benchmark/legacy/` with a WITHDRAWN header.
- Doc fixes: the install line is `pip install ".[exact]"` (TokenMe is not on
  PyPI); `argument-hint` is gone from `skills/tokenme/SKILL.md` and the
  lite/full/ultra modes from `docs/decision-guide.md` (they never existed);
  "Four optimizer primitives" became "What is implemented today" and "Not
  implemented"; `tokenme quality` is labelled an experimental heuristic lint
  (40% recall on the audit corpus), not a safety gate, in `--help` and
  `docs/quality-guard.md`, which no longer lists signals or an override comment
  that the code does not have. (TM-23, TM-24)
- Badges: the hard-coded "76 tests" count is gone, and Python 3.8 is marked
  "declared" until a 3.8 CI cell has run.
- Owner action: correct already-published external posts with a link to
  CLAIMS.md.

### Changed (behaviour)

- **Quality guard removal-detection rebuild (P3-8, TM-05, TM-06, TM-07),
  advisory.** Rules now live in a declarative table
  (`tokenme/quality_rules.py`: rule id, category, languages, severity,
  rationale, positive and negative examples, all run by `selfcheck`). Rule ids
  are finer (`removed.validation.call`, `removed.auth.decorator`), and auth
  removals form their own `auth` category. Severity is the highest finding
  severity, never a weighted sum: auth and security HIGH; validation, error
  handling and tests MEDIUM; error handling HIGH when the removed handler or
  finally block releases a resource or raises; accessibility LOW (markup files
  only, so Python `role =`/`alt =` names no longer count). Python
  `--before/--after` pairs are also compared by syntax tree
  (`tokenme/quality_ast.py`: removed except/finally/raise/assert, auth and
  rate-limit decorators, rewritten guard conditions); a file that does not
  parse adds the note `ast_unavailable` and falls back to the line rules.
  **Breaking:** `--json` now prints schema `tokenme.quality/2`
  (`docs/schemas/quality-2.json`, a flat `findings` list with severity);
  `--schema 1` keeps the v0.x shape for one release. New `--fail-on
  {info,low,medium,high}` (default `low`: any finding exits 1). The
  pre-commit example in docs/quality-guard.md is advisory, and TokenMe never
  runs git. No added-weakening rules (P2-8 outcome C is not recorded).
  `bench/quality/evaluate.py` scores the dev corpus (in-sample, exploratory:
  `bench/quality/RESULTS.md`) and refuses the held-out gate until the sealed
  corpus exists.
- **Quality guard correctness fixes (P2-8, TM-05, TM-06, TM-07).**
  `tokenme quality` now counts per file and hunk. A removed safeguard is
  cancelled only by the same signal added back in that hunk, or by the
  identical line reappearing elsewhere (a moved line), so adding `validate()`
  in another file no longer hides a removal. Every finding carries a rule id
  and `file:line` (`--json` gains `items` and `skipped_files`). Markdown,
  text, LICENSE, NOTICE and CHANGELOG files are skipped, and comment and
  docstring lines no longer trigger the logic rules. The regexes now match
  `try:`, `finally:`, `try {`, `panic!("...")`, `.catch(() => ...)`,
  `@login_required`, `@limiter.limit`, `@permission_classes`, and `csrf*`
  except `csrf_exempt`. `verify=False` no longer counts as "verify added
  back". `!=` replaced by an assignment (`:=`, `=`) is no longer "operator
  loosened", and digits inside identifiers are no longer numeric bounds.
  `--before/--after` now diffs with context hunks and uses the `--after`
  path for line reports. The guard still does not detect added weakenings.
  On the audit's 42 diffs, in-sample (the fixes were written against them),
  it now flags every removed-safeguard diff and no benign one; there is no
  held-out number yet.
- **Router v5: benchmark-phrase modes quarantined (P1-6, TM-04).** The
  `tool-heavy` and `minimal-code` task modes, and the read-only phrases
  copied from benchmark tickets ("engineering manager", "section headings",
  ...), no longer apply by default. `ROUTER_VERSION` is `"5"`. Set
  `TOKENME_EXPERIMENTAL_TASK_MODES=1` to get router/prompt v4 back
  byte-identically; with it, the rendered text matches the recorded
  `skill_sha256` of all 10 `tokenme_v4` tasks in `runs_v4_luna_2`. Default
  routing uses structural signals instead: code-file names and backticked
  identifiers count as code, a document name such as `api.md` does not, and
  a "change no files" clause or a summary/report request with no edit verb
  selects `prose-only`. Integrators that relied on the two modes must set
  the flag. Routes now carry `high_stakes` and `experimental_task_modes`.
- **High-stakes output is always expanded (TM-21, TM-29).** Every default
  rendering starts with the core invariants; an expanded summary always adds
  the output gate, the read-only mode included (v4 dropped it, for example
  on a security report). The sentence budget is rendered from
  `summary_policy()` (expanded said "1-2 sentences" while the policy allowed
  5). Destructive and security verbs in Indonesian, Spanish, Portuguese,
  German and French now count, as do code verbs in those languages. A bare
  "token" no longer marks a task high-stakes; it needs auth, secret,
  credential or session next to it, or must be a named credential (access,
  API, refresh, bearer, personal access, session token). API, private, SSH
  and signing keys, certificates, TLS and cookies are high-stakes, as are
  German "entfernen" and Portuguese "remover"/"deletar".
- **Route feedback is validated (TM-22).** `route-feedback` rejects a key
  that `tokenme route` cannot print (exit 2); the docs example key is fixed.
  `load_feedback()` skips and counts lines with a bad key, outcome or
  non-numeric count instead of raising, and `tokenme route --feedback` notes
  the skipped count on stderr.
- **`--adaptive` learns from paired feedback (TM-20, experimental).** Without
  a caller-supplied saving, the net benefit is the difference of mean
  `--total-tokens` between a route key and its baseline (same key,
  `tools=0;context=0`) once each has 3 outcomes; a route with more quality
  failures than its baseline is skipped. The never-reached bounded-tool
  branch of the default prompt is removed.
- **Quality guard kept; added weakenings go to semgrep/bandit (P2-8, TM-05).**
  The pre-declared comparison ran with bandit 1.8.6, ruff 0.15.12 and
  semgrep 1.184.0: on the dev corpus semgrep flags all 5 added weakenings
  and no comparator flags any of the 20 removals, so the outcome is
  "weakening=A; removal=keep". `bench/quality/compare.py` no longer scores a
  semgrep run that aborted on an invalid rule file as "no findings".
- **Quality guard false positives (TM-07).** Line rules ignore text inside
  string literals (`log.info("auth ok")` is not an auth check), and
  `not x` rewritten as `x is None` / `x === null` / `len(x) == 0` is no
  longer a dropped negation.

- **tiktoken never downloads (TM-32).** With the optional `tiktoken` extra
  installed, TokenMe loads an encoding only when its BPE file is already in
  tiktoken's cache (`TIKTOKEN_CACHE_DIR`, `DATA_GYM_CACHE_DIR` or
  `<tmp>/data-gym-cache`). On a cold cache, counts fall back to `~est`
  instead of fetching the file. Pre-fetch once yourself to get
  `tiktoken:<enc>` counts (see `docs/LOCAL_DATA.md`). When tiktoken is
  installed but the file is missing, the CLI now says so once on stderr;
  hooks stay silent. (P1-5)
- **Tokenizer follows the model (P1-5, TM-18).** `gpt-4o*`, `gpt-4.1*`,
  `gpt-5*`, `o1`/`o3`/`o4*` and `codex*` map to `o200k_base` through an
  anchored table (`hello1` no longer matches `o1`); `gpt-3.5*` and `gpt-4`
  stay on `cl100k_base`. `tokenme count` and unknown models now use
  `o200k_base` (was `cl100k_base`); `TOKENME_ENCODING` overrides the default.
  Text containing `<|endoftext|>` is counted with the tokenizer instead of
  silently falling back to `~est`.
- **`~est` is calibrated (P1-5).** Without a cached tokenizer, counts come
  from a stdlib model fitted against `o200k_base` per content class (prose,
  code, log, json). On 120 held-out samples it is within 15% for 93-100% of
  each class; the v0.1.0 heuristic managed 17% for prose. The band and
  Wilson intervals are in `docs/measurement.md`
  (`benchmark/calibration/`, corpus in `tests/fixtures/tokcal/`).
  `estimate.heuristic_tokens_lower()` gives a conservative lower bound.
  `~est` numbers therefore differ from earlier versions.
- **Router budgets are real sizes (P1-5, TM-19).** `MODULE_BUDGET_TOKENS`
  and `CORE_BUDGET_TOKENS` are the `o200k_base` counts of the rendered
  prompt strings (31/32/57/29 and 99, was 115/145/160/180 and 160), read at
  import from `tokenme/data/prompt_tokens.json` by content hash, so
  `tokenme route` reports `estimated module tokens: 57` for a tools route,
  not 160. `route --json` adds `budget_basis`.
- **Exit codes are now a documented contract** (see `docs/exit-codes.md`):
  0 ok, 1 quality risk found, 2 usage or input error, 3 internal error.
  Crashes used to exit 1 with a traceback, the same code as "risk found".
  They now exit 3 with a one-line message. A missing or unreadable input file
  now exits 2 with `tokenme: error: <file>: <reason>`. **Scripts that treated
  any non-zero code as "risk" should test for exactly 1.** (TM-10, TM-24)
- Argument errors print one line, `tokenme: error: ... (see 'tokenme --help')`,
  in place of argparse's usage block. They still exit 2.
- New `--debug` flag (or `TOKENME_DEBUG=1`) prints tracebacks for errors.
- **Session ids are sanitized.** Ids outside `[A-Za-z0-9_-]{1,64}` (and
  Windows device names such as `CON`) are stored as `h-<sha256[:16]>`; this
  covers `--session`, `TOKENME_SESSION`, `CLAUDE_CODE_SESSION_ID`,
  `CLAUDE_SESSION_ID`, `TERM_SESSION_ID` and hook payload `session_id`. Env
  ids with other characters used to be stripped (`a.b` -> `ab`) and are now
  hashed, so they start a new file. Existing legacy files are still listed
  and readable (`report --session <old name>`); new events go to the safe
  name. The CLI prints a one-line notice when it hashes an id. (TM-11)
- `tokenme record --raw/--raw-tokens` without `--kept/--kept-tokens` exits 2.
  The library stores such events as `measurement_status: "unknown_kept"`
  with `kept: null`, excluded from savings, instead of a fabricated 100%
  saving. (TM-12)
- `estimate.is_estimate()` is False for `given` and `provider:*`, so reports
  label host-supplied counts `given` (or `mixed`) instead of `~est`. (TM-13)
- Hooks pass the payload `session_id` (after `TOKENME_SESSION`).
- **Hooks can no longer break or stall a session.** `hooks/hook_record.py`
  and `hooks/hook_response.py` run everything, imports included, inside
  `try/except BaseException` and always leave through `os._exit(0)` with no
  stdout (a non-zero exit on Stop forced a paid continuation turn). stdin is
  read on a daemon thread with a 1 s deadline and an 8 MiB cap; an open,
  oversized or invalid stdin records nothing. Hook counts are heuristic
  (`method: "~est"`, plus `metadata.chars` and `metadata.bytes`); tiktoken
  is never loaded in a hook, so hook events may differ from earlier
  tiktoken-labelled ones. (TM-02, TM-26)
- **`hooks/hooks.json` holds only schema-valid keys.** `command_win`,
  `_note`, `_comment` and `setup` are gone. Each bash command runs only when
  `TOKENME_PYTHON` is set (no `python3` default), ends in `|| true`, and the
  recording hooks are `async` with a 5 s timeout. Prefer `tokenme print-hooks`.
  (TM-02; see the TM-25 entry below for the current command shape)
- **One hook implementation (P1-2).** The hook code moved to
  `tokenme/hooks/entry.py` (`entry.py record` / `entry.py response`), which
  the plugin, `print-hooks` configs and the wheel share.
  `hooks/hook_record.py` and `hooks/hook_response.py` are now thin shims, kept
  so v0.1.0 configs work until they are replaced. **`print-hooks` output
  changed:** commands now call `<install>/tokenme/hooks/entry.py record|response`,
  and `--hooks-dir` names the folder that holds `entry.py`. Re-run
  `print-hooks` and replace older entries; `tokenme doctor` lists them.
  `hooks/hooks.json` is now the plugin hook file. It calls
  `"${CLAUDE_PLUGIN_ROOT}/tokenme/hooks/entry.py"` and no longer reads
  `TOKENME_DIR`. (TM-25)

### Added

- **Replication kit (P4-4; dev tooling).** `bench/replicate.sh` and
  `bench/replicate.ps1` (wrapping `bench/replicate.py`):
  `--analysis-only` re-runs `bench/analyze.py` on the published, redacted
  confirmatory data under `bench/results/c1/` and compares the sha256 of every
  regenerated `report.json` (and `gates.json`) with the published file,
  after a ledger-chain check and a leak scan; `--live` re-runs a prereg with
  the replicator's own keys (paid, needs `TOKENME_BENCH_ALLOW_SPEND=1`);
  `--publish` writes the redacted copy (ledgers, manifests, reports, prompts,
  scored records, `REDACTION.json`); `check-log` checks that
  `bench/REPLICATIONS.md` has an entry by the charter's second analyst, not
  the maintainer, recording a sha256 match. `benchmark/redact.py` now
  re-chains a hash-chained ledger it had to redact (and refuses one whose chain
  is already broken), and `--check` also flags `gho_`/`ghs_`-style GitHub,
  `ASIA`, Slack and Google key shapes. `bench/analyze.py --prereg` names the
  prereg explicitly (sha256-checked). External reviewers get
  `bench/reviews/CHECKLIST.md`; their notes are published unedited. Nothing is
  published or replicated yet: P4-2 has not run.
- **Gate-driven defaults, generated claims and a staged release (P4-3).**
  `tokenme/defaults.py` reads `tokenme/_defaults_generated.py`, which
  `python bench/report.py --sync` writes from `bench/results/c1/gates.json`
  (`bench/report.py --gates` applies the P4-2 decision rules to prereg-hashed
  confirmatory reports). An unset `TOKENME_POLICY`, `TOKENME_COMPRESS` or
  `TOKENME_CONTINUITY` now means "the gate-driven default"; `print-hooks` and
  the plugin `hooks/hooks.json` follow the same defaults. There is no
  gates.json yet, so **every optimizer feature is still off** and behaviour is
  unchanged; `TOKENME_POLICY=off`, `TOKENME_COMPRESS=off` and
  `TOKENME_CONTINUITY=0` turn a default off explicitly.
  `tests/test_defaults_match_gates.py` fails when the defaults, hooks.json or
  the generated README and CLAIMS.md blocks drift from the gates. The README
  benchmark section is now that generated block; its earlier exploratory
  paragraphs moved unchanged to `BENCHMARK_RESULTS.md`. `claims_lint` refuses
  a README cost or token number without a `class=confirmatory` anchor, and a
  confirmatory anchor whose evidence lacks a `prereg_sha256`.
- **`tokenme unhook SETTINGS [--disable-plugin] [--check]` and
  `docs/ROLLBACK.md` (P4-3).** `unhook` prints a settings file without its
  TokenMe hook handlers (it never writes); `--check` exits 1 while any is
  active. ROLLBACK.md gives the kill switch, unhook, plugin disable and
  version pin commands; `tests/test_rollback.py` runs its POSIX block on a
  fixture install.
- **Release workflow (P4-3).** `.github/workflows/release.yml`: PyPI trusted
  publishing, release candidates through TestPyPI with a clean-venv
  `selfcheck` on Linux, Windows and macOS, and a final release only after a
  7-day candidate soak with no open P0/P1 issue. `scripts/release_gate.py`
  refuses to publish when claims_lint, `benchmark/recompute.py --check`, the
  wheel-contents test (`tests/test_plugin_package.py`, new) or
  test_defaults_match_gates fails, or the tag does not match the version.
  The workflow has never been triggered and no trusted publisher is set up.
- **Confirmatory freeze tooling (P4-1; dev tooling).**
  `bench/prereg.py freeze --design bench/prereg/c1.json` writes both hosts'
  confirmatory preregs and `bench/prereg/PREREG-C1.md`, and refuses a dirty
  tree, any PENDING value, a missing `v0.5.0-rc1` tag or P3-9 freeze block,
  a template charter, a held-out seal touched by more than one commit, and a
  pack C that is already unsealed (the runner checks the unsealed pack
  against the seal after the prereg commit). Preregs now record the P4-2 decision rules
  and sizing. The plugin-bundle hash covers `tokenme/compress/`, so a
  compressor threshold change refuses `bench/runner.py --confirmatory`. The
  runner records the prereg commit and its time in the run manifest;
  `bench/ledger.py verify` fails when the earliest confirmatory attempt
  started before the prereg commit, and `bench/prereg.py timeline` also
  checks ancestry.
  Nothing is frozen and P4-2 (the paid confirmatory run) has not been run.

- **`tokenme compress`, a fail-closed tool-output compressor (P3-2).** The
  clean-room prototype is ported into the `tokenme/compress/` library:
  `dispatch.py` (argv dispatch through `tokenme.cmdline`, wrapper peeling,
  masked exits), `kinds/` (pytest, cargo_test, test_generic, git_status,
  git_log, git_diff, grep and json by default; log and generic opt-in with
  `--kinds` or `TOKENME_COMPRESS_KINDS`), `gates.py` (plan accounting,
  structure and count, anchors, secrets, net token win counting every added
  byte) and `result.py`. The API is `compress(raw, command, exit_code=None, *,
  host_event=None, host_cap_chars=None, token_counter=None)`, and it never
  raises. Exit inference: `PostToolUse` without a masking pipeline means exit
  0. A masked or unknown status is failure mode: failure blocks stay
  verbatim, only strict-noise pass lines are elided, and the tail is kept.
  Never compressed: stderr, reads, listings and prose. Passed through
  byte-for-byte: `rtk`/`squeez` commands and input that already carries a
  `[tokenme:` or foreign marker. A git diff hunk with elided context is split
  into recounted hunks, so the output still passes `git apply --check`. The
  CLI is `tokenme compress --command ... [--exit-code N] [--host-event E]
  [--stats]`. It is not wired into any hook yet (P3-5). The hard-coded
  checkout path is gone. The 57 prototype tests are ported, alongside a
  seeded property probe, masked-exit, exit-inference, passthrough, `git
  apply` and 30-commit log tests. Also added: `PROVENANCE.md`,
  `NOTICE-cleanroom.md`, the clean-room attestation in the PR template, and
  `bench/provenance/scan.py`; the real snapshot scan has not been run. The
  dev-corpus regression check is in `benchmark/compress_dev/`.
- **Recall store and shared redactor (P3-3).** `tokenme recall <id> [--lines
  A:B] | --gc | --purge` reads a content-addressed store,
  `$TOKENME_HOME/recall/<xx>/<sha256>.bin` plus `.meta`. The handle is 16 hex
  characters, and every id is checked against `^[0-9a-f]{16,64}$` before
  any file system access. A handle collision fails closed. Writes are atomic
  and sha256-verified, and every read re-verifies: a tampered entry exits 3
  and prints nothing. Limits are 8 MiB per entry, 256 MiB in total with LRU
  eviction, and a 7-day TTL. On POSIX the store is 0700 and its files 0600;
  on Windows it relies on the user-profile ACL. The new `tokenme/redact.py`
  flags URL passwords, key=value secrets, private keys, cloud key prefixes,
  JWTs and high-entropy runs. It is shared by the compressor's secret gate,
  tracker labels and metadata, checkpoint blocks and `doctor --bundle`; on a
  hit nothing is compressed or persisted.
- **Offline held-out gate for hook compression (P3-4).** `bench/offline/`
  ports the h2h scorer and summarizer. The arms are raw, tail-20, head-60,
  three length-matched controls, a pinned rtk binary (optional) and TokenMe,
  which runs as the hook would and must give byte-identical output over 3
  runs. The summary reports, for the reachable and all-items splits: fact
  recall, fact-safe saving, net-negative items, per-kind medians and the
  totals without the largest item. It also computes the pre-declared gate:
  recall and rule of three, no net-negative item, a 15/8/10 fact-safe
  saving with a seeded bootstrap, and an exact Wilcoxon test against the
  best length-matched control. `corpus.py` labels reachability by the P1-1
  rules, seals the corpus, and checks in git that the facts were committed
  before any scores. The corpus is currently the 14-item h2h seed, which is
  not a confirmatory batch. The verdict is therefore "not evaluable", and
  the new build flag `tokenme/data/offline_gate.json` says `passed: false`
  (docs/DECISIONS.md).
- **Opt-in PostToolUse(Bash) compression hook (P3-5, TM-01; not exposed).**
  `entry.py post-tool-use X.Y.Z` rewrites a Bash success result
  in-process. It returns `updatedToolOutput`, a copy of `tool_response` with
  only `stdout` replaced. It does so only when all of these hold:
  `TOKENME_COMPRESS=bash`, Claude Code at or above `MIN_HOST_VERSION`, not
  interrupted, not an image, at most `INLINE_CAP_CHARS` (else
  `skipped_host_spill`), the P3-4 build flag passed, a 200 ms deadline, and
  a 1.3x margin on the `~est` count plus a 15% byte saving. It never loads
  tiktoken, and the failure event stays record-only
  (`skipped_failure_event`). Rewrites are recorded as `transform_pending`.
  A `post-tool-batch` mode confirms each one by containment in the
  model-visible text: the marker plus 95% of the lines after whitespace
  normalisation. A confirmed rewrite becomes `measured`. Otherwise it
  becomes `transform_unconfirmed` and never counts. A harm proxy counts a
  `tokenme recall <id>` of the rewrite, or a re-run of the same command
  within 3 Bash calls. It demotes a kind in `$TOKENME_HOME/config.json`
  (`compress_kinds`) above a 20% harm rate over 20 events. The demotion is
  reported once by `tokenme report` and reversed by setting the kind to
  `"enabled"`. `print-hooks --compress --host-version X.Y.Z` prints the
  settings, but exits 2 until the gate has passed. With `--host codex` it
  always exits 2, because Codex cannot replace tool output. Also added:
  `scripts/bench_compress_hook.py`, which checks the latency SLO and the
  o200k net-negative safety, and the `--compress` scenarios in
  `scripts/live_smoke_claude.py` (not run). See docs/host-integration.md.
- **Opt-in compaction continuity (P3-7; off by default).** With
  `TOKENME_CONTINUITY=1`, a new `entry.py pre-compact` mode writes a
  checkpoint v2 to `$TOKENME_HOME/state/<sid>.ckpt`. It is built
  mechanically from the transcript and the event ledger
  (`tokenme/ledger_facts.py`): the first user request (at most ~300 tokens),
  edited files, the 10 most recently read files, the last 3 failing Bash
  commands with their error lines, the last TodoWrite list and recall ids.
  Each value is one line passed through `tokenme.redact`. The transcript is
  only read. `session-start` with `source: compact` injects it under a
  `TOKENME CHECKPOINT v2` marker, after the policy text when one is set. The
  block is capped at 500 tokens (a conservative `~est` bound) and 10,000
  chars. It keeps items in the priority request > failing commands > files >
  todos and recall ids, and states what it left out. Each restore is
  recorded as a `checkpoint_injection` overhead event. `print-hooks
  --continuity` adds synchronous PreCompact and SessionStart(compact)
  entries, for Claude Code only. The plugin `hooks/hooks.json` is unchanged.
  `bench/continuity/rereads.py` counts redundant post-compaction re-reads
  for the exploratory gate, which has not run (docs/DECISIONS.md).
- **Net per session (P3-6).** `tokenme report --net` shows per session:
  confirmed rewrite savings minus marker overhead, recall cost and policy
  overhead. Policy overhead is the injected tokens multiplied by the
  provider requests from the P1-4 ledger. Without a ledger it is `unknown`,
  never 0. Savings use the host-capped counterfactual
  (`tracker.host_capped`): a success above the inline cap counts as its
  preview, and a failure counts as its excerpt. The net is labelled an
  inferred model-visible delta (o200k proxy), not a cost saving, and it is
  never added to provider totals. `tracker.record()` accepts the
  transform statuses, `aggregate()` counts confirmed, pending and
  unconfirmed rewrites, and Bash events of a `tokenme recall` call carry
  `recall_of`.
- **Quality-guard comparator harness and decision rule (P2-8).** Dev-only
  `bench/quality/`: the audit's 42 labelled diffs as a dev corpus (diffs and
  before/after pairs, each tagged removed-safeguard, added-weakening or
  benign), a frozen v0.1.0 guard for the evaluator self-test, `compare.py`
  (bandit, ruff `S` rules and semgrep OSS when installed; never vendored,
  never installed, absent tools recorded as `not_run`), `decide.py` and the
  rule in `PREREG_QUALITY.md`. The held-out manifest is an empty seal until
  the independent author writes that corpus. Only ruff ran here, so the
  keep / narrow / deprecate decision is pending in `docs/DECISIONS.md`.
- **Benchmark harness: prereg, attempts ledger, runner (P2-1).** New
  dev-only `bench/prereg.py` writes a write-once `prereg.json` (schema
  `bench/prereg.schema.json`) and `PREREG-<run>.md`. They record the TokenMe
  SHA, the per-arm rendered injection hash, the plugin bundle hash, host CLI
  version and binary hash, model, effort, OS, shell, container digest, pack
  and analysis-script hashes, n, k, seed, families, margins, budget cap,
  rules and cut order. `bench/ledger.py` keeps a hash-chained, append-only
  `attempts.jsonl`, holds one OS lock per result root and writes result
  files once (O_EXCL). `ledger.py verify` exits 1 and names the first
  broken line. `bench/runner.py --host claude-code|codex` runs randomized
  complete blocks from the prereg seed in per-cell isolated homes
  (`CLAUDE_CONFIG_DIR` or `CODEX_HOME`). It prices each attempt from the
  P1-4 ledger, stops after the last complete block at the budget cap
  (`budget_stop`, exit 0), and retries only pre-API infrastructure failures,
  as attempt n+1. `--confirmatory` refuses (exit 2) on a dirty tree, a
  prereg mismatch, a prereg commit that is not an ancestor of HEAD, or a
  missing charter. Every other run is stamped EXPLORATORY. Tests use the
  MOCK agent (`bench/hosts/mock.py`) only. `--agent real` also needs
  `TOKENME_BENCH_ALLOW_SPEND=1`. `benchmark/provider_total/run.py` no
  longer launches sessions (exit 2); `--summary-only` and `--dry-run`
  still work.
- **Benchmark statistics and reporting (P2-5).** `bench/stats.py` (stdlib)
  has the exact Wilcoxon signed-rank test (dynamic programming, mid-ranks
  for ties), the exact sign test, Holm, TOST, trimmed mean,
  geometric-mean ratio, and cluster bootstrap (tasks, with optional
  repeats; expanded percentile). On the committed runs_v4_luna_2 census it
  reproduces the audit: Wilcoxon p=0.131, sign p=0.754, bootstrap CI
  [-33.1%, +0.4%]. `bench/analyze.py` writes `report.json` with ITT
  (primary) and per-protocol populations, and with decision, attribution
  and descriptive families, each with its own Holm correction. It also
  holds the A/A rule (the 99% CI of normal_b/normal contains 1.00), the
  non-inferiority bound and per-stratum harm alarm, descriptive cost per
  solved task (ratio of sums, Wilcoxon refused), and the realized MDE.
  `bench/power.py` reproduces the plan's NI power and MDE table and
  simulates coverage, the Holm null rate and the A/A false-invalidation
  rate. `bench/report.py` writes one table per run and says
  "no detectable difference (MDE x%)" unless the CI, Holm and
  non-inferiority all support a claim. It exits 2 when a prereg arm is
  missing, and it refuses README content from exploratory, mock-agent,
  multi-run or prereg-less reports.
- **Task packs (P2-2).** New dev-only `bench/tasks/`. A scored pack is one
  JSON file (`bench/tasks/schema.json`): every task has its own workspace,
  hidden multi-case tests, a reference solution, at least two bad solutions
  and format constraints. `dev/pack.json` (pack D, labelled CONTAMINATED)
  holds the 30 mechanism tickets unchanged (the audit 10-case pack is its
  `audit10` subset) plus 6 long tasks whose large workspaces are generated
  deterministically and pinned by sha256. Whether they force compaction on a
  host is untested. `example_C/pack.json` is a four-task EXAMPLE of the
  format and the seal, never a result. Pack C (48 sealed tasks) is not
  included: the independent author writes it, and `heldout_C.sha256` records
  no pack yet. Workspaces are built from the task alone. A pack-wide
  `template` fails validation, which fixes the five stale pilot sub-projects
  that were copied into every mechanism workspace. `packlib.py` checks the
  seal manifest, pack C's strata (12 per stratum, at least 20 public and 28
  IA tasks) and the IA attestation, and draws the seeded descriptive subset.
  `public_draw.py` is a stub: the seeded stratified SWE-bench Verified draw
  and its verification, with no download. `bench/lint_overlap.py` now also
  scans the dev and EXAMPLE task prompts.
- **Deterministic scoring and scorer self-test (P2-3).** New dev-only
  `bench/score/`. `score.py` marks a cell solved only if every gate passes:
  - hidden tests, run after the session on a copy of the workspace;
  - the returned message (`prose.py`: required facts, headings, word range,
    no invented numbers), never FINAL_RESPONSE.md;
  - read-only fixture hashes (`fixture_modified`);
  - diff hygiene: added LOC, new files, new dependencies;
  - the SWE-bench grader for public tasks. This is a stub that fails with
    `swebench_grader_unavailable` unless `TOKENME_SWEBENCH_PYTHON` is set;
    it has not been run.

  No LLM judge takes part in any gate. `selftest.py --pack dev` passes all
  36 tasks: every reference passes and every bad solution fails.
  `bench/runner.py` now scores real cells this way, writing
  `returned_message.md` and `score.json`. For `--agent real` it refuses
  (exit 2) a pack without hidden tests and any pack whose self-test fails.
  On every run it refuses a sealed pack whose manifest, IA attestation or
  5-gram overlap check fails. The cell prompt now asks for the answer as the
  last message instead of FINAL_RESPONSE.md. `mechanism_score.score()`
  takes `message=` and says when it fell back to the file.
- **Policy v2 candidates and opt-in injection (P1-7, TM-23).**
  `tokenme/policy.py` defines C1 (scope plus one focused check), C2 (C1 plus
  turn economy) and C3 (C2 plus a result-first, terse reply), each at most
  150 o200k tokens with a `TOKENME POLICY v2 <sha8>` marker, plus
  length-matched neutral texts N1-N3 for the control arm. New hook modes
  `entry.py session-start` and `subagent-start` print one byte-stable
  `additionalContext` object only when `TOKENME_POLICY` names a policy;
  **the default is off**. On resume the hook skips the injection when the
  transcript tail already holds the same marker after the last compaction;
  compaction always re-injects. Each injection is recorded as a
  `policy_injection` overhead event (raw 0, kept = its token count, so a
  negative delta). The plugin `hooks/hooks.json` gains SessionStart and
  SubagentStart entries that are no-ops unless `TOKENME_POLICY` is set;
  `print-hooks --policy` prints the same for settings files and Codex. New
  `tokenme print-agents-md --policy ID` prints (never writes) an AGENTS.md
  block as a fallback for hosts where SessionStart context does not arrive.
  No saving is claimed; `docs/policy-selection-rule.md` fixes the dev
  selection rule before any run.
- **The skill can activate (TM-23).** `skills/tokenme/SKILL.md` has a
  "Use when ..." description, links its four references with when-to-read
  rules, and implements `lite`, `full` and `ultra` through `$ARGUMENTS`
  (empty means `full`). `docs/decision-guide.md` describes the modes again,
  now that they exist. A drift test pins "validation", "security", "exact"
  and "check" across SKILL.md, the references, `COMPILED_CORE` and the
  candidates.
- **`bench/lint_overlap.py` (P1-6).** Fails (exit 1) when a default router,
  prompt, policy (`tokenme/policy.py`) or skill literal shares a 5-word n-gram with a dev or sealed
  benchmark ticket; reviewed exceptions go in
  `docs/lint_overlap_allowlist.txt`. A provisional 46-ticket routing set
  (`tests/fixtures/router_heldout.jsonl`, 21 non-English, 20 high-stakes) is
  sha256-sealed; it was written by the implementing agent, not the
  independent author, so its hit rates are a development check only.
- **Per-tool hook extractors (P1-3, TM-01).** New `tokenme/hookio.py`. The
  hooks now record Read `file.content`, Grep in content, files and count
  modes, Glob filenames, MCP text blocks (other block types are counted by
  type), WebFetch `result`, Bash `stdout` and `stderr` (both, or stderr
  alone), and the written content of Write, Edit, MultiEdit and
  NotebookEdit. A failed tool call (`PostToolUseFailure`) is recorded with
  `status: failure_event`. That event is opt-in with
  `print-hooks --failure-event` because it is not yet verified on the pinned
  host. WebFetch is now in the default matcher. Every event carries
  `observed_by`, per-channel chars, and chars, bytes and `~est` tokens. A
  result of an unknown shape is stored as kind `unrecognized_shape` with key
  names only, and `report` counts it. **Behaviour change:** the hook path is
  record-only. It ignores a payload's `raw_output_length`, so no hook event
  is ever `measured`. Both hook modes now share one handler.
  `scripts/bench_hooks.py` times each tool type.
- **Host-usage ledger (P1-4, TM-28).**
  `provider.parse_claude_transcript_ledger()` reads Claude Code
  transcripts. It counts each `message.id` once, taking the largest value
  of each field across streamed lines, and totals input, 5m and 1h cache
  writes, cache reads and output per model. It splits out sidechain and
  subagent messages, counts malformed lines and ledgers a truncated final
  line. It reads UTF-8, UTF-8 with BOM and UTF-16. The Stop hook folds new
  transcript lines into `$TOKENME_HOME/ledger/<sid>.json` from a byte-offset
  checkpoint (`TOKENME_NO_LEDGER=1` turns this off). New commands:
  `tokenme ledger [--session ID | --transcript PATH | --since 7d] [--json]
  [--cost]` and `provider-usage --format {codex-jsonl,claude-jsonl,auto}`
  (the default is still `codex-jsonl`). `report` shows host-observed usage
  in its own section, never merged with TokenMe deltas. The Codex ledger
  now flags `cached > input` and `reasoning > output` as `consistency:
  inconsistent`. `print-hooks --host codex --usage` adds an optional
  record-only `PostModelRequest` hook.
- **Dated price table (P1-4).** `tokenme/pricing.py` and
  `tokenme/data/price_table.json` hold one row per model and effective date:
  input, cached input, 5m and 1h cache writes, output, and the source URL.
  The Claude rows were transcribed from the official pricing page on
  2026-11-06 and re-checked against a fresh fetch of that page the same day.
  Claude Haiku 5.5 has no row: it is priced per request by prompt length,
  which a session total cannot apply, so its cost prints `unknown`.
  The owner still has to confirm the API model id for each row.
  The `gpt-5.6-luna` row comes from the benchmark scripts and is labelled
  `(unverified)`. `cost()` returns `unknown` for a model with no row, or for
  usage whose parts exceed the whole. It never guesses a price.

- **Claude Code plugin (P1-2, TM-25).** `.claude-plugin/plugin.json`
  (MIT, no `mcpServers`) and `.claude-plugin/marketplace.json` make the
  repository installable with `claude plugin install tokenme@tokenme` or
  `claude --plugin-dir`. The plugin hooks are no-ops until `TOKENME_PYTHON`
  is set. Codex gets no plugin manifest yet (its plugin-root variable is
  undocumented) and keeps using `print-hooks --host codex`. The wheel now
  ships `tokenme.hooks` and, under `<prefix>/share/tokenme/`, the skill,
  `hooks.json` and the plugin manifests.
- **`tokenme doctor [--json] [--bundle]` (P1-2).** A read-only check of the
  interpreter (WindowsApps alias, `py` launcher, temp dir), TOKENME_HOME
  (writable, not OneDrive/Dropbox/iCloud), the BPE cache, hook configs
  (parse and schema), legacy v0.1.0 entries (FAIL, with the exact JSON to
  delete), double registration of the plugin plus settings entries (WARN),
  other optimizers (rtk, caveman, ponytail, squeez, token-optimizer: INFO),
  the Claude Code version read from disk against `MIN_HOST_VERSION`, and the
  ledger's size and age. Exit 0, or 1 on any FAIL. `--bundle` writes a
  redacted JSON (no home path, user name, e-mail or key shapes, and no
  command text) to `$TOKENME_HOME/support/`. It is never uploaded.
- **Host contract (P1-1).** `tokenme/hostcaps.py` holds every host
  assumption: `FAILURE_EVENT = "PostToolUseFailure"`,
  `SUBSTITUTION_ON_FAILURE = False`, the Bash `updatedToolOutput` key set,
  the inline, preview and failure-excerpt caps, and `MIN_HOST_VERSION`.
  `tokenme/cmdline.py` ports the prototype's masked-exit detector
  (`|| true`, `| tail`, `;`, `set +e`). `docs/host-conformance.md` and
  `tests/fixtures/host/` record the seven probe groups. **They are
  docs-derived and not observed**, pinned to Claude Code 2.1.123 (read from
  the install dir) and an unpinned Codex. `scripts/host_spike/run_spike.py`
  (`--plan`, `--live`, `--analyze`, `--compare`) and its `Dockerfile`
  re-probe a real host. `--live` is paid and needs
  `TOKENME_SPIKE_ALLOW_SPEND=1`.
- `scripts/live_smoke_claude.py` / `live_smoke_codex.py`: the paid nightly
  smoke (`claude -p --plugin-dir`, >= 1 event for the run's session_id). New
  nightly jobs `host-probe` and `live-smoke` run only when
  `TOKENME_LIVE_PROBES=1`. New CI job `package` and hook-e2e steps cover the
  wheel, the v0.1.0 upgrade replay and Windows paths (spaces, non-ASCII,
  over 260 chars). None of these jobs has run on GitHub yet.

- `scripts/claims_lint.py`: every percentage and token total in README.md,
  BENCHMARK_RESULTS.md, `docs/*.md` and the benchmark reports needs an
  `<!-- evidence: <json path>#<key> class=... -->` anchor whose key exists;
  exploratory and recomputed-historic numbers must also say "exploratory" or
  "in-sample". `docs/claims_allowlist.txt` exempts host limits and constants.
  The evidence lives in `benchmark/evidence/claims_audit.json`. CI's lint job
  runs it. `tests/test_claims.py` covers the lint, CLAIMS.md and the grep
  checks; `tests/test_docs_examples.py` runs every fenced `tokenme` example in
  the docs against `tests/fixtures/docs/`. (P0-7)
- `docs/CHARTER.md`, `bench/charter.json` and `bench/charter.schema.json`: a
  programme charter template (roles, independent author and second analyst,
  an illustrative budget cap, per-host caps, cut order, clean-room asset
  provenance). Names and the real budget are placeholders for the owner.
  `bench/attestations/IA_ATTESTATION.md` is the unsigned attestation form.
  `tests/bench/test_charter.py` validates it and checks
  `bench/_cleanroom/SHA256SUMS`. `.gitattributes` keeps `bench/_cleanroom/`
  byte-exact. (P0-9)
- `benchmark/recompute.py`: an independent recompute (stdlib only, own
  `turn.completed` parser, no `tokenme` import) of every `benchmark/**/runs*`
  directory. `--all --out benchmark/history` writes the run census
  `benchmark/history/RUN_HISTORY.{json,md}`: all 31 batches, including smoke
  runs, aborted runs and unpublished variants, with per-arm totals, delta vs
  the batch's own Normal, policy sha256 and integrity flags
  (`usage_rewritten_after_result`, `result_total_mismatch`,
  `manifest_cells_mismatch`, `mixed_invocation`, `missing_cells`, ...).
  Batches that drop off the disk stay listed as `not_on_disk`.
  `--check CLAIMS.md` recomputes every `reproduced` row (exact tokens,
  +-0.01pp) from the raw runs, or from the committed census where the raw
  runs are not in the checkout. `benchmark/redact.py` writes a redacted copy
  of run artifacts (absolute paths, e-mails, key shapes, command output) and
  `--check` gates publication. Raw JSONL stays gitignored for now.
  `tests/test_recompute.py` covers both. (P0-8)

- `docs/THREAT_MODEL.md` (assets, adversaries, fail-open/fail-closed rule per
  component) and `docs/LOCAL_DATA.md` (every file TokenMe writes, its
  content, retention and how to remove it). (P0-6)
- `tests/test_invariants.py`: import allowlist for `tokenme/` and
  `hooks/`, a no-network probe over every CLI command and both hooks, the
  hook-output allowlist (no `permissionDecision`, `updatedInput`,
  `decision`, `continue` or `stopReason`), and write containment checked
  against `docs/LOCAL_DATA.md`. `tests/mutation/invariant_mutants.json`
  holds four seeded mutants for `run_mutants.py --mutants` (new option);
  the nightly mutation job runs them. (P0-6)
- `tokenme purge --older-than DAYS [--session ID] [--dry-run] [--json]`
  deletes session files last written more than DAYS ago. Optional
  `retention_days` in `$TOKENME_HOME/config.json` is the default for
  `--older-than`. Nothing is deleted automatically. It also removes old
  spill files of a session.
- `tokenme sessions --compact` folds spill files (see Fixed, TM-14) into
  their session file under the lock.
- `tokenme print-hooks --host {claude-code,codex} --shell {bash,powershell}
  [--python PATH] [--hooks-dir DIR]` prints a hook settings snippet and never
  writes one. Commands use an absolute interpreter (default: the running
  one; relative names, the `py` launcher and WindowsApps aliases exit 2),
  `-S` and absolute script paths, and always exit 0 (`|| true`, or
  `"shell": "powershell"` with `; exit 0`). (TM-02)
- `TOKENME_DISABLE=1` is a global kill switch: every hook exits 0, prints
  nothing and touches no file.
- `scripts/bench_hooks.py` measures p95 latency of the Bash record hook
  path (n x k runs, gate 150 ms on Windows, 100 ms elsewhere).
- **CI workflows** (`.github/workflows/ci.yml`, `nightly.yml`,
  `seed-tiktoken-cache.yml`). Unit tests and selfcheck run on ubuntu,
  windows and macos x Python 3.8-3.14, and 3.15 is advisory. Further legs:
  exact tokenizer (BPE from the actions cache, never downloaded), whole
  suite under network deny, hook e2e through real shells, launchers, stress,
  regression proof, source lint and hook latency. A nightly mutation
  ratchet runs too. The workflows are written and checked locally
  (`tests/test_ci_workflows.py`) but have **not run on GitHub yet**.
  (P0-1, TM-30)
- `docs/SUPPORT_POLICY.md` sets the Python floor at 3.8 through v0.5.x and
  lists the tested set and the CI legs. `docs/RELEASE_CHECKLIST.md` adds the
  host-hygiene gate and the mutation score history.
- `scripts/hostcheck.py [--assert-clean] [--from-fixture F] [--out F]` is a
  read-only JSON snapshot of how the host resolves Python: `py --list-paths`,
  the Software\Python registry keys, PATH, `which` and ~/.local/bin. With
  `--assert-clean` it exits 1 if the default interpreter is under a temp or
  scratchpad directory or a PythonCore entry has no executable.
- `scripts/lint_source.py` checks for 3.8 grammar, BOMs, mojibake and bare
  `python`/`python3`/`py` subprocess spawns in tests/, bench/ and scripts/.
  (TM-09)
- `scripts/regression_proof.py` checks every `@regression("TM-xx")` test.
  Each one must fail on v0.1.0 with AssertionError and pass on HEAD.
- `tests/mutation/run_mutants.py --targeted | --random N` runs the audit's
  18 targeted mutants, re-anchored to the current code, and seeded AST
  mutants. The ratchet takes `--min-killed` and `--min-score` floors.
- `tests/_support.py`: `run_cli()` and `run_hook()` always spawn
  `sys.executable` in a sandbox where TOKENME_HOME, HOME, USERPROFILE,
  APPDATA and LOCALAPPDATA point into a per-test temp dir.
- pyproject.toml lists the 3.8-3.14 classifiers.
- **Benchmark arms as data** (`bench/arms/*.toml`, `schema.json`,
  `armlib.py`). The arms are normal, the in-run A/A `normal_b`,
  `neutral_ctrl` (TokenMe record-only plus the length-matched neutral text on
  the same SessionStart channel), `tm_c1`-`tm_c3`, `tm_hint_v01` (the
  retracted v4 hint, byte-identical, Codex only) and the shipped competitors
  ponytail 5.3.3 and rtk 0.49.0, with caveman 4.0.1 and squeez 1.49.2 as
  stretch arms. Validation refuses a competitor-named arm unless it is a
  `vendor` install with a pinned version and sha and an activation probe.
  It refuses prompt-text imitation arms, competitor arms outside the
  descriptive family, and token-optimizer (PolyForm Noncommercial).
  `bench/arms/install.py plan` prints each vendor's install recipe. `execute`
  refuses outside the disposable Linux container
  (`bench/container/Dockerfile`) and refuses any unverified recipe. The
  recipes are marked `verified = false`, and three still have an OWNER
  placeholder for the source URL. `bench/arms/activation.py` runs each
  cell's probes and applies the gates: a competitor needs at least 90% of
  its cells activated or it is labelled "not functional in this setup";
  TokenMe needs at least 99%. `bench/runner.py --wiring` runs 1 trial per arm
  on 1 dev task and takes `scripts/hostcheck.py` snapshots before and after
  (new `--compare BEFORE AFTER`). Only the mock agent has run it. No
  competitor has been installed. (P2-4)
- TokenMe's hook records `skipped_foreign_transform` (`command:rtk`,
  `command:squeez` or `output:squeez`) when another product already rewrote
  a shell command or its output. TokenMe will never transform such a result
  (`tokenme/coexist.py`). (P2-4)
- `bench/replay.py` computes a zero-cost replay ceiling over recorded
  transcripts. It applies the host event rules, the host-cap counterfactual
  and the clean-room prototype on reachable items. The ceiling is saved
  tokens x re-reads x cache-weighted price, divided by session cost, per
  stratum. It also reports the exact-repeat share and identical-failure
  streaks. `bench/REPLAY_CEILING.md` comes from 423 historic Codex sessions.
  Codex cannot substitute output, so their ceiling under the host contract
  is 0, and the 0.58% figure is an offline counterfactual only. With 0
  Claude Code pilot/dev transcripts, the cc_compress decision is not
  evaluable. On the h2h corpus, the plan's 25.4% reproduces only with a
  selection that includes a failure event and a prose item. The spec rule
  gives 35.70% on 7 items. (P2-6)
- `bench/pilot/pilot.py` plans the A/A pilot (normal vs normal_b, 20 seeded
  stratified dev tasks x k=3 per host) and measures a result root: cost per
  session, per-cell log SD, Beta concentration, error rate, wall time, the
  99% A/A CI and ledger verification. `bench/power.py --from-pilot` locks n
  and k per host. Its output is byte-identical for the same input. It also
  projects the budget (planned cells x pilot mean cost x 1.3) against the
  charter caps and applies the cut order. No pilot has run, so
  `bench/pilot/PILOT_AA.md`, `docs/DECISIONS.md` and
  `bench/prereg/PREREG-C1.draft.md` record "not executed". (P2-7)
- Dev candidate selection (P3-9; dev tooling, no runtime change).
  `bench/select.py` writes the EXPLORATORY dev designs: pack D, 20 tasks at
  k=2, with arms cc_normal, cc_neutral, cc_C1..C3, plus cc_compress only if
  the P3-4 and P2-6 gates allow it. Codex gets cx_normal, cx_neutral and 2
  candidates. The script then applies the selection rule to the combined
  report: at most 0.97 geometric-mean cost ratio against neutral, a solve
  rate at most 5 pp below the control's, and at most 3 Claude Code and 1
  Codex candidates. It renders the `bench/DECISIONS.md` entry. `check-log`
  fails when the rule hash changed, when a dev root or attempt is not
  logged, or when the logged advanced list differs from the script's. The
  logic lives in `bench/selection.py`, because a module named `select`
  would shadow the stdlib one. `freeze` and `verify-freeze` pin the
  rendered policy text and threshold hashes in
  `bench/prereg/PREREG-C1.draft.md` for tag `v0.5.0-rc1`.
  `bench/ledger.py verify` also accepts a directory of result roots.
  `docs/policy-selection-rule.md` is now version 2, in line with the plan.
  It changed before any dev session ran, and version 1 is kept as
  superseded. `tests/test_defaults_off.py` checks that policy injection,
  compression, continuity and the experimental task modes are all off by
  default. No dev run has been made, and nothing is frozen or tagged.

### Fixed

- **Phase 2 review fixes.**
  - Quality guard: a file named like a licence or changelog but with a code
    extension (`history.py`, `notice.js`) is scanned again; only names with
    no extension or a prose one are skipped. A hunk whose context starts
    inside a docstring no longer hides the code after the closing quotes.
    `#[test]` and other Rust attributes are not comments. A removed line
    counts as moved only when the re-added copy keeps a neighbouring line,
    so `@login_required` re-added above an unrelated view is reported. (P2-8)
  - `bench/quality/compare.py` counts comparator findings on the AFTER lines
    inside the 3-line-context diff hunks, not only on changed lines: a pure
    deletion changes none, which gave every linter 0% removed-recall by
    construction. Re-run with ruff 0.15.12: no case changed its flag;
    PREREG_QUALITY.md records the amendment. (P2-8)
  - Codex policy arms: the AGENTS.md the host adapter writes joins the
    scoring baseline (`score_cell(..., delivered=)`), so a correct cell is no
    longer failed with `new_file:AGENTS.md`. (P2-3, P2-4)
  - `bench/runner.py`: `--resume` refuses a changed schedule, arm set, k,
    seed, pack or prereg. A crash mid-cell resumes as attempt n+1 (the
    leftover directory is ledgered as `orphaned`); an exception inside a
    cell is recorded, and a crash still writes `run_end` with status
    `error`. The budget projection starts from a prior per-cell estimate
    (`--est-cell-usd` or `budget.est_cell_usd`; a capped real run without one
    is refused) and is checked again before every cell, so the first block
    can no longer overshoot the cap. A pack with `pack_id` C gets the seal,
    attestation, structure and overlap gates even with `sealed: false`, and
    is refused unless sealed. (P2-1, P2-2)
  - `--confirmatory` also checks the runner's own checkout (analysis scripts
    and plugin bundle) against the prereg, refuses a pack declared
    `contaminated` and a prereg whose host binary sha256 is `unknown`, and
    with `--agent real` compares the launched binary's sha256. (P2-1, P2-2)
  - The prereg pins each arm's resolved `bench/arms/<id>.toml` spec (env,
    activation probes and threshold, vendor post-cell commands) and the
    TOML's sha256; the runner uses the pinned spec and `prereg check`
    refuses a changed TOML. Text files are hashed with CRLF read as LF and
    `.gitattributes` keeps the pinned files LF, so a prereg checks across
    `core.autocrlf` checkouts and OSes. (P2-1, P2-4)
  - Every runner event anchors the attempts head (count and line hash):
    `ledger.py verify` and `analyze.py` now catch dropped trailing attempts,
    and a run with fewer terminal cells than planned is `incomplete`, not
    `complete`. (P2-1)
  - `analyze.py`/`report.py` apply the activation gate: a competitor below
    90% is "not functional in this setup" with no ratio, CI or Holm row, and
    a TokenMe arm below 99% is flagged. `--readme` also refuses an invalid
    A/A check, a status other than complete, missing terminal cells or a
    TokenMe arm below its KPI. (P2-4, P2-5)
  - `benchmark/provider_total/run.py --dry-run` writes nothing and reports
    an arm whose sibling-checkout source is absent instead of crashing.
- **Phase 1 review fixes.**
  - The hook entry point appends the package root to `sys.path` instead of
    prepending it, so a stray top-level module in site-packages (a `pathlib`
    backport) can no longer shadow the stdlib and silently drop events. (TM-25)
  - The Stop-hook ledger skips a transcript line longer than the ingest cap
    and counts it as `oversized_lines` with a warning, instead of stalling
    the offset for good. Transcripts that share a session id keep separate
    sub-states and are summed (with a warning), instead of resetting each
    other. (P1-4)
  - `cmdline.masked_exit()` fails closed on subshells, groups, command
    substitution, `!`, compound commands and unbalanced quotes, and treats
    any later `;`, newline, `||` or `&` after a real program as masking
    (`pytest > log; cat log`). (P1-1)
  - On resume, policy injection is skipped only when the marker sits in a
    host-injected context entry after the last parsed `compact_boundary`
    entry; user text or tool output that quotes the marker, or the word
    `compact_boundary`, no longer changes what is injected. (P1-7)
  - An unknown `TOKENME_ENCODING` gets its own notice ("unknown encoding")
    instead of the uncached-BPE one. (TM-18)
  - `tokenme doctor` has a `plugin_shell` check: on Windows with the plugin
    enabled and no Git Bash found, it FAILs (the plugin's bash hook commands
    cannot run under the PowerShell fallback).
  - Plugin and marketplace descriptions list the SessionStart/SubagentStart
    hooks and the transcript ledger.

- **Launchers (TM-31).** `.gitattributes` pins `bin/tokenme` and `*.sh` to
  LF (`*.cmd`/`*.bat` to CRLF), so a Windows checkout also runs under WSL
  and Git Bash. `bin/tokenme.ps1` and `bin/tokenme` now prepend to
  `PYTHONPATH` instead of replacing it. `bin/tokenme` honours
  `TOKENME_PYTHON` and falls back from `python3` to `python`.
  `tokenme.ps1` honours `TOKENME_PYTHON` and returns the exit code.
- **Concurrent appends no longer lose or tear events.** The old
  create-and-delete `.lock` file fell through to an unlocked append when
  Windows raised `PermissionError` under contention, and a leftover lock
  added ~3 s to every record. Writers now hold an OS lock on `<sid>.lock`
  (`msvcrt.locking` / `fcntl.flock`, released by the OS if the holder dies)
  and write each line with one `os.write` on an `O_APPEND` fd. After a 3 s
  lock timeout the event goes to `<sid>.spill-<pid>-<ns>.jsonl`, which
  `load_session`, `report` and `sessions` merge (ordered by `ts`). `.lock`
  files are no longer deleted. (TM-14)
- One undecodable or torn line in a session file no longer aborts `report`
  and `sessions`. Lines are decoded one by one; bad ones are skipped and
  counted as `corrupt_lines` (new key in `aggregate()` and `report --json`,
  shown in `report` and `sessions`). (TM-15)
- A session file named `.jsonl` (from an id that sanitized to empty) is now
  listed under its real name instead of losing its events. (TM-11)
- stdout and stderr are reconfigured to UTF-8 (`errors="replace"`). A
  piped `tokenme quality` on Windows no longer crashes with
  `UnicodeEncodeError` on an emoji. stdin is decoded as UTF-8, not the ANSI
  code page. (TM-10)
- Input files and stdin are BOM-sniffed. UTF-16 LE/BE logs (for example from
  PowerShell 5.1 `>`) and BOM-prefixed JSONL now parse.
  `provider-usage` warns `no turns parsed` when a non-empty file yields
  zero turns. (TM-28)
- `tokenme/quality.py` and `tokenme/layer4.py` were saved with a BOM and
  double-encoded (mojibake) text. They are now plain UTF-8, and their
  user-facing literals are ASCII (`->`, `-`, `x`). (TM-09)
- `layer4.parse_checkpoint` accepts `-`, `*` and en-dash bullets and empty
  field values. `Done:` and `Decisions:` items are now parsed; before this fix
  they were always empty. (TM-09)
- **Phase 0 review fixes.**
  - A cached tiktoken BPE file is used only when its SHA-256 matches
    tiktoken's published hash. A corrupt or truncated file used to make
    tiktoken delete it and download it again; it now falls back to `~est`
    and the file is left alone. (TM-32)
  - `benchmark/redact.py --check` now also flags UNC paths
    (`\server\share\...`), URL-encoded drive and home paths
    (`C%3A%5CUsers...`) and `~/` or `~\` paths, and redaction removes them.
    (P0-8)
  - `run_mutants.py` copies every file git tracks or would track into its
    scratch tree, not just the code dirs, so the unmutated baseline passes
    and a score is reported. The nightly invariant-mutant step no longer
    passes `--no-baseline`; without a passing baseline every mutant, a no-op
    one included, counted as killed. The test write guard no longer accepts
    every write under the tmp dir, so a checkout under `%TEMP%` still
    catches a cwd write. (P0-1, P0-6)
  - `tests/test_regression_blackbox.py` adds `@regression` tests for TM-02,
    03, 10, 14, 15, 26 and 28 that drive only the CLI, the hooks and
    `tracker.record()`, so `scripts/regression_proof.py` proves them against
    v0.1.0. Before this, those ids appeared only in docstrings.
  - The recompute/redact tests spawn children with `-s` and a scrubbed env in
    place of `-I`, so the CI netdeny `sitecustomize` also applies to them.
  - A new `hook-schema` CI job fetches the SchemaStore Claude Code settings
    schema and validates `hooks.json` and `print-hooks` output against it
    (`TOKENME_REQUIRE_SCHEMASTORE=1` makes a missing schema fail, not skip).
    It has not run on GitHub yet.
  - `cli._closed_stdout` uses CPython's `_winapi` instead of `ctypes`, so the
    runtime package has no `ctypes` import and no exception to the P0-6 import
    rule.
- **Phase 3 review fixes.**
  - **Breaking for compressor plugins (contract v2, P3-1 / TM-17).**
    `context.pack_segments` now verifies plugin claims instead of trusting
    them. `CompressionResult.original_sha256` is required; a v1 plugin that
    leaves it empty is rejected as `missing_hash` and its segment is kept
    unchanged. A lossless claim must round-trip through the plugin's
    `decompress()` or keep original lines in order with exact marker counts
    (`unverified_lossless` otherwise). A lossy result needs a host
    `recall(handle)` (`register_recall` or the new `recall=` argument) that
    returns the original bytes (`unverified_recovery` otherwise). Pinned
    security and error segments change only with
    `allow_pinned_transform=True` and a byte-exact round trip.
  - A structural "lossless" result that replaces lines with
    `[tokenme: N lines elided]` markers is no longer accepted on the
    markers alone. The elided lines are not in the text, so it now also
    needs a `recovery_handle` that the host recall verifies (recorded as
    `verified: structure+recall`). Before this fix, a plugin could replace a
    whole segment with one marker and pass as lossless. (TM-17)
  - `pack_segments(..., budget_tokens=0)` no longer admits a zero-token
    non-pinned segment. (TM-16)
  - `generate_checkpoint` and `parse_checkpoint` are now inverses
    (`tests/test_layer4_roundtrip.py`, 500 seeded cases). An empty list is
    written inline as `(none)` and reads back as `[]`. Open files whose
    names contain a comma are written as a nested list. Line breaks in a
    value are folded into spaces. (TM-08)
  - `config_audit` scans a file passed twice, or under another spelling,
    only once, instead of reporting it as a duplicate of itself. It hashes
    with `md5(usedforsecurity=False)` so FIPS builds work, with a fallback
    for Python 3.8. `repeated_instruction` now flags the same rule line
    repeated within a file; before, any file with three rules starting
    "Never" was flagged. (TM-27)
  - `tokenme.redact` adds two classes. `auth_header` covers
    `Authorization:`/`Proxy-Authorization:` values (Bearer, Basic, Token,
    ...) and a bare `Bearer <credential>`. `keyed_hex` covers a run of 20 or
    more hex characters shortly after a credential word ("deploy key
    4e31..."). Hex tokens never reached the entropy threshold, so such output
    could be written to the recall store in plaintext. A bare hex string
    with no credential word nearby is still not flagged. (P3-3)
  - `tokenme recall <id>` no longer serves an entry older than the TTL
    (exit 2, "expired"), even before a write or `--gc` removes it. Storing
    the same content again restarts its TTL. `recall --purge` takes the
    store lock. (P3-3)
  - Auto-demotion never rewrites a `config.json` that exists but does not
    parse, because that would drop the user's other settings. The demotion
    is then kept in `compress_state.json`, and the notice says so. (P3-5)
  - `benchmark/compress_dev/dev_eval.py --check` now fails when overall
    saved% is more than 1pp from the prototype's figure. Before, it passed
    when only the same-fixture subset was within 1pp. Its README now says
    the dev-corpus gate is missed (65.90% against 67.6%, -1.70pp). (P3-2)
  - The property probe's hash-seed check runs the full 4,000 cases under
    each of `PYTHONHASHSEED` 0, 1 and 42, not 400. (P3-2)
- **Phase 4 review fixes.**
  - `bench/report.py --gates` passes a feature on a host only when every
    listed run that tests it passes there; a failing confirmatory run is no
    longer outvoted by another run, and `defaults_problems` refuses a
    gates.json whose passed feature has failing evidence. Validity now
    applies the prereg's own rules: `terminal_share_min` (95%) instead of
    100% of cells, the pre-declared `budget_stop` as a valid end,
    `holm_family_max` (m <= 3 Claude Code, m = 1 Codex), `activation_min`
    (99% for a TokenMe arm; an unmeasured rate fails) and an in-run A/A
    arm (a report without one, `aa_valid: null`, is invalid). (P4-3)
  - `report.py --sync` refuses while a hand-written README paragraph still
    calls a feature whose gate passed "off by default". (P4-3)
  - `bench/ledger.py verify` fails closed: a run the chained records call
    CONFIRMATORY needs a readable CONFIRMATORY run manifest, an
    unparseable `prereg_commit_utc` is a broken ledger instead of a crash,
    and the check uses the earliest attempt start, not the first record.
    `prereg.py timeline` reports an unreadable manifest and a recorded
    commit time that differs from git's. (P4-1)
  - `prereg.py freeze` no longer needs the unsealed pack C: the pack hash
    comes from the committed seal and n from `sizing.n`, a pack already
    unsealed is refused, and `bench/runner.py --confirmatory` checks the
    unsealed pack against the seal after the prereg commit, so the
    documented order (freeze, commit, unseal) works. (P4-1)
  - Release tags are `vX.Y.Z` and `vX.Y.ZrcN` only. `v0.5.0-rc1` is the
    protocol freeze tag: `release.yml` ignores `v*-rc*` and the gate refuses
    it, so pushing it no longer starts a release. The soak needs an
    annotated candidate tag (a lightweight tag only carries its commit's
    date) and a final tag on the soaked candidate's commit. (P4-3)
  - `tokenme unhook` prints ASCII-only JSON, and docs/ROLLBACK.md writes it
    with `Out-File -Encoding ascii` in PowerShell, so the rolled-back
    settings.json has no UTF-8 BOM (`Set-Content -Encoding utf8` added one in
    Windows PowerShell 5.1). On Windows the test runs that block. `unhook`,
    `unhook --check` and doctor recognise TokenMe hook commands by whole
    word or entry path, so a user hook such as
    `~/tokenmeter-dashboard/format.sh` is no longer removed. (P4-3)
  - `replicate.py publish` compares the prereg path with `--repo`
    case-insensitively on Windows, and the docs run the kit as
    `sh bench/replicate.sh`, which needs no executable bit. (P4-4)
