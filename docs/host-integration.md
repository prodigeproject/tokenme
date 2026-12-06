# Host integration: opt-in Bash output compression (P3-5)

TokenMe's hooks only record by default. This page describes the one path
that can change what the model sees: Claude Code's `PostToolUse` hook for
Bash, which may return a compressed `stdout` through `updatedToolOutput`.

**Status: not exposed.** The option depends on the offline held-out gate
(P3-4, `bench/offline/`). That gate has not been evaluated on a
confirmatory corpus, so the shipped build flag
(`tokenme/data/offline_gate.json`) says `passed: false`. While it does,
`tokenme print-hooks --compress` exits 2, and the hook never rewrites
anything, even with `TOKENME_COMPRESS=bash` set. The compressor stays a CLI
tool (`tokenme compress`) and is experimental.

## When the hook rewrites

`entry.py post-tool-use X.Y.Z` rewrites a result only when every condition
holds. Otherwise it records the call like `record` does, with the reason
in the event's `compress_skip` field, and prints nothing.

| Condition | Skip reason when it fails |
|---|---|
| `TOKENME_COMPRESS=bash` is set | (plain record) |
| the event is `PostToolUse` | `skipped_failure_event` on `PostToolUseFailure` |
| the tool is `Bash` | `skipped_tool` |
| `tool_response` has the Bash keys `stdout`, `stderr`, `interrupted`, `isImage` | `skipped_shape` |
| `interrupted` and `isImage` are both false | `skipped_interrupted_or_image` |
| `stdout` is not empty and is at most `INLINE_CAP_CHARS` | `skipped_empty`, `skipped_host_spill` |
| the configured host version is at or above `MIN_HOST_VERSION` | `skipped_host_version` |
| the P3-4 build flag says the gate passed | `skipped_gate_not_passed` |
| no other product rewrote the command or output (rtk, squeez) | `skipped_foreign_transform` |
| `compress()` finished within 200 ms | `skipped_deadline` |
| `compress()` applied a rewrite | `skipped_passthrough` |
| the kind is not demoted by the harm proxy | `skipped_kind_demoted` |
| the hook's margin holds (below) | `skipped_margin` |

The margin sits on top of the compressor's own net-win gate. The saving
must be at least 1.3 times the larger of 24 tokens and a tenth of the raw
tokens, counted with the calibrated `~est` heuristic, and the rewrite must
also save at least 15 percent of the bytes. The hook never loads tiktoken.
The margin covers the heuristic's error, and
`scripts/bench_compress_hook.py --safety` recounts every accepted rewrite in
o200k.

The reply is a copy of `tool_response` with only `stdout` replaced, so the
key set matches the Bash shape exactly. A mismatched shape is silently
ignored by the host, and the hook does not emit one. The failure event is
never rewritten: the host documents no output substitution there.

## Confirmation by containment

A rewrite is first recorded as `transform_pending`. That event stores raw
and kept counts, the recall id and 12-hex hashes of the rewrite's
non-marker lines, never its text. A `PostToolBatch` hook (`entry.py
post-tool-batch`) then reads the model-visible `tool_result` text. The
rewrite becomes `measured` when that text holds the marker (the recall id,
or `[tokenme:` for a lossless rewrite) and at least 95 percent of the
rewrite's lines, compared with all whitespace removed. Otherwise it becomes
`transform_unconfirmed`, which never counts. A rewrite that no batch
confirms stays pending and does not count either.

## Harm proxy and auto-demotion

A rewrite counts as harmed when the agent later runs `tokenme recall <its
id>`, or re-runs the same command (whitespace-normalised) within the next 3
Bash calls of the session. Per kind (pytest, cargo_test, git_log, ...), the
harm rate is the number of harmed rewrites divided by the number of
rewrites. When the rate is above 20 percent over at least 20 rewrites, the kind is
demoted: `$TOKENME_HOME/config.json` gets
`"compress_kinds": {"<kind>": "demoted"}` and the next `tokenme report`
prints a one-time notice. To restore the kind, set the value to
`"enabled"`. Its counts then restart from zero. The proxy state lives in
`$TOKENME_HOME/compress_state.json`. It holds hashes of commands, never
their text.

## Settings

Once the gate has passed:

```
tokenme print-hooks --compress --host-version 2.1.123 --shell bash   # exit 2 until the gate passed
```

This prints the default entries with these changes:

- Bash moves from the async `record` entry to a synchronous `post-tool-use`
  entry, because the host must wait for `updatedToolOutput`.
- A `PostToolUseFailure` entry records failed calls. Failed re-runs feed
  the harm proxy.
- An async `PostToolBatch` entry confirms rewrites.

The plugin's `hooks/hooks.json` does not carry these entries while the
option is not exposed.

**Codex:** `print-hooks --host codex --compress` exits 2. A Codex
`PostToolUse` hook cannot replace tool output; it can only block with
feedback.

## Latency SLO

`scripts/bench_compress_hook.py` runs the hook as a separate process, the
way the host runs it, on 200 Bash payloads per run over 3 runs, from a
temporary copy of the package whose build flag is set to passed. The SLO is
a p95 of at most 150 ms on Linux and 250 ms on Windows. The last local run
(Windows 10, Python 3.12 venv) had a worst p95 of 190 ms, a pass. Only 5 of
the payloads came from the shipped dev corpus. The other 195 were
synthetic, because the remaining dev roots are local captures that are not
distributed. Linux has not been measured.

## What is not verified

No live Claude Code session has run this path. Three things are
docs-derived and unconfirmed on the pinned host:

- that `updatedToolOutput` reaches the model;
- that `PostToolBatch` exists and carries the model-visible text;
- where the transcript lands.

`scripts/live_smoke_claude.py --compress` is the nightly check: three
paid sessions that look for the marker, every failing id, a `measured`
event, a byte-exact recall, and a `skipped_failure_event` on a run that
exits 1. It refuses to start before the gate has passed. A session-cost
claim can come only from the P4-2 live arm.
