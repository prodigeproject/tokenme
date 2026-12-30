# Audit coverage

Status of the 32 code-audit findings (TM-01..TM-32) and the plan items
(P0-1..P4-4) in the current working tree of branch `p0-safety-floor`
Checked on 2026-11-07, re-checked 2026-11-16 (TM-05, TM-07, TM-20,
P2-8), Windows 10, Python 3.13.13 and 3.12.11.

Every row was re-checked by running code, not by reading the changelog:

- **Repro**: the audit's original repro (or the closest equivalent against
  the new API) was re-run by a scratch script outside the repo, against a
  sandbox `TOKENME_HOME`.
- **Test**: the named test module was run on its own
  (`python -m unittest discover -s tests -p <file>`). All passed.

Status: **fixed** = the repro no longer reproduces and a test covers it;
**partially** = the main defect is fixed but part of the finding or its
suggested fix is still observable or not built; **open** = still
reproduces. No finding is open.

Summary: 31 fixed, 1 partially (TM-01), 0 open.

## Findings

| id | status | evidence (code change and re-run result) | test |
|---|---|---|---|
| TM-01 | partially | Recording is fixed. `tokenme/hookio.py` has extractors for each tool: Bash stdout and stderr, Read `file.content`, Grep, Glob `filenames`, `mcp__*` `content[].text` (list or object), WebFetch and writes. The repro sent 7 payloads (Bash, stderr-only Bash, Read, two MCP shapes, Grep, Glob) through `tokenme/hooks/entry.py record`: 7 events were written, exit 0, no stdout. The audit saw 1 event. Compaction is built (opt-in `post-tool-use`, which returns `updatedToolOutput` for Bash, P3-5). It cannot be turned on: `tokenme/data/offline_gate.json` has `passed: false` and `print-hooks --compress` exits 2. So by default the hook still saves no tokens. | `tests/test_hookio.py` (16 OK), `tests/e2e/test_compress_hook.py` (17 OK) |
| TM-02 | fixed | `hooks/hooks.json` has only schema-valid keys (no `command_win`, `_note`, `setup` or `TOKENME_DIR`). It calls `"${CLAUDE_PLUGIN_ROOT}/tokenme/hooks/entry.py"` and ends each command in `\|\| true`. `.claude-plugin/plugin.json` exists. `print-hooks --shell powershell` emits handlers with `"shell": "powershell"`. The plugin `hooks.json` itself uses bash syntax only. | `tests/e2e/test_hook_commands.py` (17 OK, 1 skip): `test_tm02_*`, `test_hooks_json_and_print_hooks_validate` |
| TM-03 | fixed | Repro: payload `session_id: "abc-123"` sent through record and Stop/response. Events landed in `sessions/abc-123*.jsonl`, with no `day-*` file. | `tests/e2e/test_hook_commands.py::test_tm03_*` |
| TM-04 | fixed | Router v5: `ROUTER_VERSION == "5"`, and `TOKENME_EXPERIMENTAL_TASK_MODES` is off by default, so tool-heavy and minimal-code routes never appear. A prose request about `docs/api.md` now routes `task_mode=prose-only` with `layers=[1]`; before, `api` counted as code. Routing uses structural signals. There is a sealed held-out paraphrase set (`tests/fixtures/router_heldout.jsonl`). The suggested "real install" benchmark arm is tooling only and has not run (P2-4, P4-2). | `tests/test_router.py` (21 OK) |
| TM-05 | fixed | Removal false negatives are fixed: `try:`, `finally:`, `panic!("x")`, `.catch(() => x)` and `verify=True` -> `verify=False` are flagged, plus the Python AST layer (`tokenme/quality_ast.py`). Dev corpus (in-sample): 20/20 removed safeguards at MEDIUM or above. Added weakenings are out of scope by the pre-declared P2-8 rule: re-run 2026-11-08 with bandit 1.8.6, ruff 0.15.12 and semgrep 1.184.0 (semgrep-rules@16b9e6d), semgrep flags 5/5 added weakenings and no comparator flags any removal, so outcome is `weakening=A; removal=keep` and the docs send added weakenings to semgrep/bandit. | `tests/test_quality_rules.py`, `test_quality_ast.py`, `test_quality_dev.py`, `test_quality_scope.py` |
| TM-06 | fixed | Accumulators are keyed per file and hunk, with moved-line matching. Repro: `a.py -validate(user_input)` plus `b.py +validate(config)` now gives `ok=False`; before, it gave `ok=True`. | `tests/test_quality_dev.py`, `tests/test_tokenme.py` (77 OK) |
| TM-07 | fixed | LICENSE and markdown files are skipped (`skipped_files=['LICENSE']`). Every item carries `rule_id`, `file` and `line`. Python `role =`/`alt =` renames and `retry_v2` -> `retry_v3` are clean. Line rules now ignore text inside string literals: `log.info("auth ok")` -> `log.info("login ok")` gives `ok=True` (was `removed.auth.call` HIGH). `if not x:` -> `if x is None:` (also `=== null`, `len(x) == 0`) gives `ok=True` (was `logic.negation_removed`). Dev corpus still 0/17 benign flagged. | `tests/test_quality_rules.py` (rule examples), `tests/test_quality_dev.py` |
| TM-08 | fixed | Repro: `parse_checkpoint(generate_checkpoint(...))` returns all five fields equal to the input. An empty file list round-trips to `[]` (was `['(none)']`). | `tests/test_layer4_roundtrip.py` (11 OK) |
| TM-09 | fixed | No BOM in any `tokenme/`, `hooks/` or `tests/` .py file. An ASCII checkpoint parses. `scripts/lint_source.py` (rejects BOMs and non-ASCII literals) rc 0. | `tests/test_lint_source.py` (11 OK), `tests/test_cli_io.py` |
| TM-10 | fixed | `tokenme/_io.py` (`configure_stdio`, `read_input` with BOM and UTF-16 sniffing). Repro: an emoji diff via file and via stdin both exit 1 with no traceback, and the emoji is preserved. A UTF-16LE diff on stdin exits 1. Exit-code contract 0/1/2/3 is in `docs/exit-codes.md`. | `tests/test_cli_io.py` (29 OK) |
| TM-11 | fixed | `tracker.safe_session_id` keeps `[A-Za-z0-9_-]{1,64}` and hashes anything else to `h-<sha256[:16]>`. `_session_path` asserts containment. Repro: `--session ../../escaped`, an absolute-path session and `TOKENME_SESSION=../..` all write `sessions/h-*.jsonl` inside the home. Nothing escaped, and there is no `.jsonl` file. | `tests/test_tracker_safety.py` (30 OK) |
| TM-12 | fixed | Repro: `record --raw k.txt` without kept exits 2. The library stores `kept=None`, `measurement_status="unknown_kept"`. | `tests/test_tracker_safety.py` |
| TM-13 | fixed | `is_estimate("given")` and `is_estimate("provider:codex")` are False. Repro report line: `tokens saved: ... (... net over measured events, given)` (was `~est`). | `tests/test_tracker_safety.py` |
| TM-14 | fixed | `tokenme/_lock.py`: `msvcrt.locking` / `fcntl.flock` with retry, and PermissionError counts as contention. One `os.write` per event, with spill files when the lock is held. The `TOKENME_STRESS=1` acceptance test (16 processes x 400 records of about 9 KB) gave exactly 6400 events, 0 corrupt. Mutant `lock_noop` is killed. | `tests/test_concurrency.py` (14 OK; `test_tm14_stress_16x400` OK with `TOKENME_STRESS=1`) |
| TM-15 | fixed | Repro: an invalid UTF-8 line appended to a session. `report` and `sessions` both exit 0, with no traceback, and the corrupt line is reported. | `tests/test_tracker_safety.py`, `tests/test_regression_blackbox.py` (10 OK) |
| TM-16 | fixed | Repro: a 501-token non-pinned segment with budget 10 is dropped (basis `tokenizer`). Fifty 1-token segments with budget 50: `estimated_tokens` 49 = the real count of the packed text, and the separators are counted. `budget_tokens=0` admits nothing. Output keeps input order `t1,t2,t3`. | `tests/test_context_contract.py` (13 OK) |
| TM-17 | fixed | Contract v2 in `tokenme/context.py`. Repro: a "liar" lossless compressor leaves the security segment intact. With no hash it is rejected (`missing_hash`). A lossy plugin with `allow_lossy` does not touch the pinned Traceback. | `tests/test_context_contract.py` |
| TM-18 | fixed | Anchored table: gpt-5, gpt-5.6-luna, gpt-4.1, codex-mini-latest and o3-mini map to `o200k_base`. `hello1` falls to the `o200k_base` default and no longer matches `o1`. gpt-4 and gpt-3.5 map to `cl100k_base`. `encode(..., disallowed_special=())`. | `tests/test_estimate.py` (26 OK) |
| TM-19 | fixed | Budgets are computed from the rendered strings: `{layer1 31, layer2 32, layer3 57, layer4 29}`, core 99. `tokenme route --text 'inspect verbose pytest output'` prints `estimated module tokens: 57` (was 160). | `tests/test_estimate.py`, `tests/test_router.py` |
| TM-20 | fixed | `adaptive_route` derives the expected saving from paired route feedback when the caller gives none: route key vs. its baseline (`tools=0;context=0`), 3 outcomes each with `total_tokens`, saving = difference of mean totals (`basis: paired_feedback`, signed). A route with more quality failures than its baseline is skipped. Repro: 3x9000 vs 3x12000 tokens -> `net_tokens` 3000, `apply`, layer 3 kept; 12500 vs 12000 -> -500, `skip`. `tokenme route --adaptive --feedback` does the same end to end. The unreachable bounded-tool branch was removed from `prompt.py`. | `tests/test_router.py::PairedFeedbackTest` |
| TM-21 | fixed | A security report route has `summary_mode=expanded`, and the rendered text now contains the output gate. The sentence budget comes from `summary_policy()` (no "1-2 complete sentences" under expanded). | `tests/test_router.py` |
| TM-22 | fixed | Repro: `{"route_key":"k","retries":"two"}` -> `load_feedback` skips the line and does not raise. The docs-style key `code=0;tools=1;...` is rejected by `valid_route_key`, and `route-feedback` exits 2 on it. | `tests/test_router.py` |
| TM-23 | fixed | `skills/tokenme/SKILL.md`: no `argument-hint`, and the description starts "Use when ...". lite/full/ultra are now really implemented via `$ARGUMENTS`, with the four `references/*.md` linked and when-to-read rules (P1-7). | `tests/test_skill.py` (3 OK), `tests/test_policy.py` (12 OK) |
| TM-24 | fixed | Repro: `count`, `provider-usage` and `compare` on missing files each exit 2 with one line, `tokenme: error: <file>: No such file or directory`, and no traceback. README install line is `pip install ".[exact]"`. Fenced docs examples are executed. | `tests/test_docs_examples.py` (2 OK), `tests/test_cli_io.py`, `tests/test_claims.py` (21 OK) |
| TM-25 | fixed | Repro: `pip wheel . --no-deps --no-build-isolation` now contains `tokenme/hooks/entry.py`, `tokenme/data/*.json` and `share/tokenme/skills/tokenme/SKILL.md`. `print-hooks` rc 0, and there is a read-only `tokenme doctor`. | `tests/test_plugin_package.py` (9 OK), `tests/e2e/test_plugin_package.py` (10 OK), `tests/test_doctor.py` (17 OK) |
| TM-26 | fixed | Hooks never import tiktoken: an in-process probe showed `'tiktoken' in sys.modules == False` after a record. Record hooks are `async: true`. Measured: Bash record of 2000 lines, median 151 ms (audit: 437-660 ms with tiktoken); `python -S -c pass` takes 19 ms. | `tests/e2e/test_hook_commands.py::test_tm26_hooks_never_load_tiktoken` |
| TM-27 | fixed | Repro: a CLAUDE.md with 3 "Never" and 3 "Do not" rules, passed twice, gives no `repeated_instruction` or `duplicate_content` findings. The md5 call uses `usedforsecurity=False`. | `tests/test_layer4_roundtrip.py` |
| TM-28 | fixed | A BOM-prefixed Codex line gives `turns=1` (was 0). `cached > input` gives `consistency: inconsistent`, `flags: ['cached_input_tokens > input_tokens']`. A PowerShell 5.1 UTF-16LE file gives `provider-usage` `turns: 1`. `parse_claude_transcript_ledger` parses `message.usage`, deduped by message id. | `tests/test_provider_claude.py` (27 OK, 1 skip), `tests/test_cli_io.py` |
| TM-29 | fixed | "Perbaiki validasi input di upload.py ..." -> `layers=[2]`. "Hapus tabel lama di database produksi." -> `high_stakes=True`, `summary=expanded`. "Reduce token usage of the README prompt examples." -> `brief` (bare "token" is no longer high-stakes). | `tests/test_router.py` |
| TM-30 | fixed | The suite grew from 76 to 1096 tests (unittest), adding CLI subprocess, hook e2e, multiprocess, quality corpus, round-trip and calibration tests. There is a stdlib mutation ratchet, `tests/mutation/run_mutants.py`, with 18 targeted mutants (`targeted_mutants.json`), in CI/nightly. Re-run here (`--targeted --fast --no-baseline --only`): `lock_noop`, `session_id_unsanitized` and `compress_hash_check_off` were all killed, 3/3 (see note). The full 18-mutant run (about 5 min of suite time per mutant) was not repeated here. selfcheck now reports 52 assertions. | `tests/test_mutation_runner.py` (14 OK), `tests/test_ci_workflows.py` (12 OK) |
| TM-31 | fixed | `.gitattributes`: `bin/tokenme text eol=lf`, `*.sh eol=lf`. `git ls-files --eol` shows `bin/tokenme` as `w/lf`. `bin/tokenme.ps1` sets PYTHONPATH. WSL was not run. | `tests/test_launchers.py` (6 OK) |
| TM-32 | fixed | `estimate._load` loads a BPE only when `_bpe_cache_ok` (cached). On a cold cache it uses `~est` with a one-time notice. `TIKTOKEN_CACHE_DIR` is documented in `docs/LOCAL_DATA.md`. A runtime no-network probe runs in `tests/test_invariants.py`. | `tests/test_invariants.py` (28 OK), `tests/test_estimate.py` |

Note on TM-30: `python tests/mutation/run_mutants.py --targeted --fast
--no-baseline --only lock_noop session_id_unsanitized compress_hash_check_off`
printed `killed 3/3 (score 1.00)`, rc 0. All three mutants survived in the
audit's run. The other 15 targeted mutants were not re-run in this check.

## Plan items

| id | status | why |
|---|---|---|
| P0-1 | partial | Built: CI matrix, nightly, `scripts/hostcheck.py`, `scripts/lint_source.py`, mutation ratchet, SUPPORT_POLICY and RELEASE_CHECKLIST. Pending owner action Step 0: `python scripts/hostcheck.py --assert-clean` exits 1 on this machine ("not clean"). |
| P0-2 | implemented | `tokenme/_io.py`, BOMs removed, exit-code contract (TM-09, TM-10 fixed). |
| P0-3 | implemented | `safe_session_id`, path containment, `unknown_kept`, tolerant decoding, `purge` (TM-11, TM-12, TM-13, TM-15). |
| P0-4 | implemented | `tokenme/_lock.py`, single-write appends, spills. The 16x400 stress test passes (TM-14). |
| P0-5 | implemented | Hooks are wrapped in `try/except BaseException` plus `os._exit(0)`, read stdin with a deadline and a cap, and honour the `TOKENME_DISABLE` kill switch. The full Claude Code settings schema is fetched in CI instead of vendored: only subset schemas are in `tests/fixtures/schema/`. |
| P0-6 | implemented | `tests/test_invariants.py` (import allowlist, no-network probe), THREAT_MODEL, LOCAL_DATA. |
| P0-7 | implemented | README restated, CLAIMS.md, Retractions in CHANGELOG, `scripts/claims_lint.py` rc 0. Correcting the external posts is an owner action. |
| P0-8 | implemented | `benchmark/recompute.py --check CLAIMS.md`: 6 reproduced rows, 0 failed. RUN_HISTORY census and `benchmark/redact.py` are in place. |
| P0-9 | partial | CHARTER.md and `bench/charter.json` exist, but the charter `status` is `template`: the staffing (IA, SA) and budget are not signed. `bench/_cleanroom/` is preserved with SHA256SUMS. Its PROVENANCE.md is at the repo root, not inside the frozen dir. |
| P1-1 | partial | The spike tooling, `tokenme/hostcaps.py` and the fixtures exist. Every probe is `docs-derived`: no live host run (`docs/host-conformance.md`). |
| P1-2 | implemented | Plugin manifests, the shared `tokenme/hooks/entry.py`, doctor and the Windows path tests. `.codex-plugin/` was not added: plugin hooks are unverified on Codex, so `print-hooks --host codex` is used. The live smokes have not run. |
| P1-3 | implemented | `tokenme/hookio.py` per-tool extractors (TM-01 recording). |
| P1-4 | implemented | Claude transcript ledger, `tokenme/pricing.py`, dated price table. |
| P1-5 | implemented | Anchored encoding table, cache-only tiktoken, calibrated `~est` (TM-18, TM-19, TM-32). |
| P1-6 | implemented | Router quarantine, high-stakes expansion, held-out set, lint overlap (TM-04, TM-21, TM-29). |
| P1-7 | implemented | `tokenme/policy.py` C1/C2/C3, SessionStart and SubagentStart injection (default off), `$ARGUMENTS` skill modes. |
| P2-1 | implemented | prereg, hash-chained ledger and runner (MOCK agent tested). Paid runs need `TOKENME_BENCH_ALLOW_SPEND=1`. |
| P2-2 | partial | Dev pack D and the example pack are built. Sealed pack C (48 tasks) and `IA_ATTESTATION.md` need the independent author. |
| P2-3 | implemented | `bench/score/` hidden tests, prose scoring and scorer self-test. |
| P2-4 | implemented | `bench/arms/*.toml` (vendor install, activation probes, A/A and neutral control). Tooling only, no run. |
| P2-5 | implemented | `bench/stats.py`, `analyze.py`, `power.py` and `report.py`. They reproduce the audit statistics (Wilcoxon p=0.131, sign p=0.754). |
| P2-6 | partial | `bench/replay.py` exists. The decision in `docs/DECISIONS.md` is pending: no pilot or dev transcripts to replay. |
| P2-7 | deferred | Needs 240 paid sessions and the owner's budget sign-off. No pilot has run, and n, k and the budget are not locked. |
| P2-8 | implemented | Comparators run with bandit 1.8.6, ruff 0.15.12, semgrep 1.184.0 (pins in PREREG_QUALITY.md). `decide.py`: `weakening=A; removal=keep`, recorded in DECISIONS.md. compare.py now fails loudly on an aborted semgrep run. |
| P3-1 | implemented | Context contract v2 and the lossless checkpoint round trip (TM-08, TM-16, TM-17). |
| P3-2 | implemented | `tokenme/compress/` library and `tokenme compress` CLI, ported from `bench/_cleanroom/`. |
| P3-3 | implemented | Content-addressed recall store and shared `tokenme/redact.py`. |
| P3-4 | partial | The offline gate harness is built. The sealed held-out corpus (at least 60 items) does not exist, so the verdict is "not evaluable" and `offline_gate.json` has `passed: false`. |
| P3-5 | implemented | Opt-in PostToolUse(Bash) compression with containment confirmation and harm proxy. It cannot be enabled until P3-4 passes. |
| P3-6 | implemented | `tokenme report --net` with host-capped counterfactuals. |
| P3-7 | implemented | Opt-in PreCompact checkpoint v2 and restore. The exploratory re-read gate has not run. |
| P3-8 | partial | Declarative rules, AST layer and schema v2 are built. The one-shot sealed evaluation is refused: there is no held-out corpus. No added-weakening rules, by P2-8 outcome A. |
| P3-9 | partial | Selection tooling and the defaults-off test exist. No dev runs and no freeze. |
| P4-1 | partial | The `bench/prereg.py freeze` tooling and refusals are built. `PREREG-C1.md` is not frozen: it needs v0.5.0-rc1, P3-9 and pack C. |
| P4-2 | deferred | The paid confirmatory run has not been executed, and `bench/results/c1/` does not exist. |
| P4-3 | partial | `tokenme/defaults.py`, `_defaults_generated.py`, the gate-sync test, ROLLBACK and `release.yml` are built. With no `gates.json`, every feature stays off. The release workflow has never been triggered. |
| P4-4 | partial | The replication kit (`bench/replicate.*`) and the redaction re-chain are built. There is no confirmatory data to publish or replicate, and no external review. |

## Suites and selfcheck (this tree)

Final run, 2026-11-16:

- Python 3.13.13, `python -m unittest discover -s tests`: Ran 1104 tests in
  577 s, OK (skipped=9).
- `.venv` Python 3.12.11, same command: Ran 1099 tests in 1331 s on a heavily
  loaded machine (a bare `python -c pass` took 0.27-2.06 s), 11 failures, all
  load-dependent and none reproducing in isolation:
  - 9 TM-02 hook subtests over their 2.0 s wall-clock bound (2.08-2.64 s);
    `e2e.test_hook_commands` and `e2e.test_compress_hook` re-run alone: 34
    tests OK on both interpreters.
  - 1 PowerShell fuzz payload exited 1; `TestFuzz` re-run 3 times: OK.
  - 1 property-probe case in one of three parallel hash-seed processes. Re-run
    alone, seeds 0, 1 and 42 give the same digest with 0 failures over 4000
    runs. The likely cause is the recall-store lock timing out under load
    (`recall_busy`), which makes the compressor pass output through unchanged:
    the probe then reports "not idempotent", although the output is correct.
- `python -m tokenme selfcheck`: all 52 assertions passed.
- `scripts/lint_source.py`: 0 findings. `scripts/claims_lint.py`: 0 findings.
- `scripts/regression_proof.py --ref v0.1.0` (local tag on 8de6180): 71 of 71
  tagged tests proven.
- `bench/quality/evaluate.py --check`: rc 0.
- `benchmark/recompute.py --check CLAIMS.md`: 6 rows, 0 failed.
