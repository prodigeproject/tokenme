# Host conformance (P1-1)

What TokenMe assumes about each host, where the assumption comes from, and
the fixture that pins it. Every value TokenMe uses lives in
[`tokenme/hostcaps.py`](../tokenme/hostcaps.py); this page and the fixtures
under `tests/fixtures/host/<host>-<version>/` are its evidence.

## Status: docs-derived, not observed

**No probe below has been observed on a live host yet.** The results were
transcribed from the official documentation on 2026-11-06:

- Claude Code: `code.claude.com/docs/en/hooks`, `/tools-reference`,
  `/plugins-reference`, `/plugins/loading`, `/plugins/marketplace-reference`.
- Codex: the Codex hooks page (`developers.openai.com/codex/hooks`, which
  redirects to `learn.chatgpt.com/docs/hooks`).

The Claude Code version is the build installed on the development machine,
**2.1.123**, read from its install directory and the npm `package.json`. The
binary was not run. The docs describe the current release, which may be newer
than 2.1.123 (they mention features from 2.1.2xx), so a probe can differ on
the pinned build. Codex is not installed here, so its version is
**unpinned**.

The fixture payloads carry a `_provenance` key that says the same thing. Each
row's Status is `docs-derived` until `scripts/host_spike/run_spike.py --live`
has captured it, and then `observed`. The live run needs a paid host session,
so it runs only in the nightly job, and only when the owner turns it on (see
"Re-probing").

## Probe results

| # | Probe group | Result | Status | Host version | Fixture |
|---|---|---|---|---|---|
| 1 | Event fired for `exit 0`, `exit 1`, `pytest -v \|\| true`, `pytest -v \| tail -5`, a `set +e` script | `exit 0`: PostToolUse. `exit 1`: **PostToolUseFailure** (input has `error` and `is_interrupt`, no `tool_response`). The `\|\| true`, `\| tail` and `set +e` forms exit 0, so they arrive as **PostToolUse** with the failing output inside; `cmdline.masked_exit()` flags them. Exit 1 of `grep`, `rg`, `find`, `diff`, `test`, `git diff` and `git grep` is a valid result. | docs-derived | claude-code 2.1.123 | `tests/fixtures/host/claude-code-2.1.123/p1_*.json` |
| 2 | Is `updatedToolOutput` honoured on PostToolUse and on the failure event? | PostToolUse: yes, but only when the value matches the tool's output shape. For Bash that is exactly `{stdout, stderr, interrupted, isImage}`, and a mismatch is silently ignored. PostToolUseFailure documents only `additionalContext`, so `SUBSTITUTION_ON_FAILURE = False`. A masked failing run is therefore the only failing output TokenMe can rewrite. | docs-derived | claude-code 2.1.123 | `tests/fixtures/host/claude-code-2.1.123/p1_exit0.json`, `p1_exit1.json` |
| 3 | What model-visible content PostToolBatch exposes | `tool_calls[].tool_response` is the content the model receives in the `tool_result` block (a string or a content-block array), not the structured object PostToolUse gets. P3-5 therefore confirms a transform by **containment** of the emitted text, not by hash (`BATCH_CONFIRM_BY`). | docs-derived | claude-code 2.1.123 | `tests/fixtures/host/claude-code-2.1.123/p3_post_tool_batch.json` |
| 4 | Where SessionStart / SubagentStart `additionalContext` lands, and whether it survives `/compact` | SessionStart: at the start of the conversation, before the first prompt. SubagentStart: at the start of the subagent's conversation. Compaction re-fires SessionStart with `source: "compact"`, so the context is re-injected rather than surviving inside the summary. | docs-derived | claude-code 2.1.123 | `tests/fixtures/host/claude-code-2.1.123/p4_*.json` |
| 5 | Codex: does SessionStart context reach the model? Does PostModelRequest carry `token_usage`? | SessionStart stdout or `additionalContext` is "added as extra developer context". PostModelRequest has `status`, `error` and `token_usage` (null when unavailable) and is diagnostic only. Codex PostToolUse cannot substitute output (`decision: "block"` replaces it with feedback). Plugins can ship `hooks/hooks.json`, but the plugin-root variable for Codex is not documented, so TokenMe ships no `.codex-plugin` yet and Codex uses `tokenme print-hooks --host codex`. | docs-derived | codex unpinned | `tests/fixtures/host/codex-unpinned/p5_*.json` |
| 6 | Plugin hook launch strategies: shell form with `${CLAUDE_PLUGIN_ROOT}`, exec form (`command` + `args`), launcher pair, each on Windows without Git Bash, Windows with Git Bash, macOS and Linux | Not determinable from the docs: all 12 cells are `null` in the manifest. What the docs do say: the shell defaults to bash, or to PowerShell on Windows without Git Bash. Exec form spawns `command` with no shell and substitutes only `${CLAUDE_PLUGIN_ROOT}`-style variables, not `$TOKENME_PYTHON`, so it would need a fixed interpreter name. **Selected:** shell form, gated on `TOKENME_PYTHON` and ending in `\|\| true` (`hooks/hooks.json`). On Windows without Git Bash that bash syntax would reach PowerShell, so the supported Windows path there is `tokenme print-hooks --shell powershell`. | docs-derived (cells unknown) | claude-code 2.1.123 | `hooks/hooks.json`, `tests/fixtures/host/claude-code-2.1.123/manifest.json` (`6.*`) |
| 7 | Success and failure output caps | A valid result stays inline up to about 30,000 chars (`INLINE_CAP_CHARS`). Beyond that the model gets a file path plus a preview of up to 2,000 chars (`PREVIEW_CHARS`). A failure stays inline up to about 10,000 chars, then becomes a head-and-tail excerpt of that size with no file path (`FAILURE_EXCERPT_CHARS`). `BASH_MAX_OUTPUT_LENGTH` (default 30,000 chars, ceiling 150,000 chars) sizes the read-back window. `additionalContext` is capped at 10,000 chars. | docs-derived | claude-code 2.1.123 | `tests/fixtures/host/claude-code-2.1.123/manifest.json` (`7.*`) |

## Unverified probes (what a live run must settle)

- **Group 1 on 2.1.123**: whether `PostToolUseFailure` exists in this build
  (it may be newer). If it does not, `exit 1` arrives as PostToolUse.
- **Group 2**: whether a matching `updatedToolOutput` really reaches the model
  on 2.1.123. The live probe checks this by containment in PostToolBatch.
- **Group 3**: whether PostToolBatch exists in 2.1.123.
- **Group 4**: the `/compact` re-injection under `claude -p`.
- **Group 5**: everything. Codex is not installed or pinned.
- **Group 6**: all 12 cells. Until they are observed, the documented Windows
  path without Git Bash is `print-hooks --shell powershell`.
- **Group 7**: the exact cap values on 2.1.123 (`bashOutputMaxChars` is a
  2.1.261+ setting).

## Re-probing

`scripts/host_spike/run_spike.py`:

- `--plan`: prints the probe plan. This is the default and runs nothing.
- `--live --host claude-code`: runs each probe through `claude -p` with a
  recorder plugin (`--plugin-dir`) and writes a capture directory. It refuses
  to start unless `TOKENME_SPIKE_ALLOW_SPEND=1` is set, because every probe is
  a paid session.
- `--analyze DIR`: turns a capture into the `results` map of a fixture
  manifest.
- `--compare DIR --against tests/fixtures/host/<host>-<version>`: exits 1 and
  names every probe whose result differs from the committed fixture.

`scripts/host_spike/Dockerfile` pins Claude Code 2.1.123 in a disposable Linux
container. The nightly `host-probe` job runs the live spike and the comparison
only when the repository variable `TOKENME_LIVE_PROBES` is `1` and an API key
secret is configured. A changed result fails the job and names the probe. The
fix is to update `hostcaps.py`, the fixture and this page together.
`tests/test_host_contract.py` keeps them consistent.
