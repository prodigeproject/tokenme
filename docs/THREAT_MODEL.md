# Threat model

TokenMe runs inside a coding agent's session: as hooks the host calls after
tool use and at the end of a turn, and as a CLI the user or the agent runs.
It sees tool output and model responses, writes local counters, and must
never weaken the host's own safety controls. This file lists what is worth
protecting, who might attack it, and which way each component fails.
The machine-checked parts are in `tests/test_invariants.py`; the stored
files are listed in [LOCAL_DATA.md](LOCAL_DATA.md).

## Invariants

1. **No network.** The runtime package (`tokenme/`, `hooks/`) imports no
   network module (socket, ssl, urllib, http, requests, ...), no
   subprocess and no ctypes, with one reviewed exception: the opt-in
   PreToolUse wrapper (`tokenme/compress/prewrap.py` `run()` and
   `entry.py` `_run_wrapper()`) starts the user's own test run or compiler/linter check (pytest, cargo
   test, go test, jest, vitest, npm test, tsc, eslint, mypy, ruff ...)
   command, the one Claude Code was about to run anyway, and nothing else.
   Every
   CLI command and both hooks run with the socket entry points patched to
   raise, and make zero attempts. tiktoken is used only when its BPE file is
   already cached with the expected SHA-256, so it never downloads, and a
   corrupt cache file falls back to `~est` instead of a re-fetch (TM-32).
2. **No permission decisions.** A hook writes nothing to stdout, except the
   opt-in policy injection (`session-start` / `subagent-start` with
   `TOKENME_POLICY` set), which prints one fixed `additionalContext`, the
   opt-in checkpoint restore (`session-start` with `source: compact` and
   `TOKENME_CONTINUITY=1`, P3-7), which appends the stored checkpoint to
   that `additionalContext` within 10,000 chars, and
   the opt-in Bash compression (`post-tool-use` with
   `TOKENME_COMPRESS=bash`, and only once the P3-4 offline gate passed),
   which prints one `updatedToolOutput` whose keys are exactly the Bash
   `tool_response` keys, with only `stdout` replaced. Any
   stdout must be a JSON object whose only key is `hookSpecificOutput`
   with `hookEventName`, `updatedToolOutput` or `additionalContext`.
   `permissionDecision`, `updatedInput`, `decision`, `continue` and
   `stopReason` are forbidden: they approve tools without a prompt, rewrite
   commands, or steer the turn.

   **One reviewed exception: the failing-output wrapper.**

   - **When it runs:** only with `pre-tool-use`, `TOKENME_COMPRESS=bash`,
     `TOKENME_COMPRESS_PRE=1`, the host version check and the P3-4 gate.
   - **What it prints:** `{hookEventName: "PreToolUse", updatedInput}` and
     nothing else. No `permissionDecision` is ever added.
   - **What it may rewrite:** only a shell-syntax-free test run or compiler/linter check whose
     first program is in `prewrap.WRAP_PROGRAMS` (never a script path) and whose
     dispatch kind is in `prewrap.WRAP_KINDS`
     command. Claude Code's optional `cd <dir> && ` prefix and ` 2>&1`
     suffix are kept as they are.
   - **The new command:** `'<python>' -S '<.../tokenme/hooks/entry.py>' run
     [--merge] -- <same command>`. Every other `tool_input` field is
     unchanged.
   - **Permission rules still apply.** Claude Code evaluates its rules
     against the rewritten command, so the hook cannot approve anything. An
     allow rule written for `pytest` does not match the wrapped command, and
     the user gets a prompt instead.
   - **How it is pinned:**
     - `test_invariants.wrapper_rewrite_ok` checks the exact shape.
     - Sensitivity tests feed it an extra `permissionDecision`, an injected
       `; rm -rf /`, a foreign script and a hostile `cd`.
     - Two seeded mutants (`wrapper_rewrite_any_command`,
       `wrapper_rewrite_allows`) must be killed.
3. **Write containment.** TokenMe writes only under `$TOKENME_HOME` (and
   `selfcheck`'s temp dir). It never writes `~/.claude/*`, `~/.codex/*`,
   `CLAUDE.md` or `AGENTS.md`. Session ids are sanitized so a hostile id
   cannot leave `sessions/` (TM-11), and recall ids are checked against
   `^[0-9a-f]{16,64}$` before any file access, so none can leave `recall/`.
4. **Honest numbers.** A saving is recorded only when both the raw and the
   kept size are known; otherwise the event says `unknown_raw` or
   `unknown_kept` and adds nothing to savings (TM-12). Heuristic counts are
   labelled `~est`, never "exact".
5. **No telemetry.** Nothing leaves the machine.

## Assets

| Asset | Why it matters |
|---|---|
| User code and the working tree | An agent tool must not modify files it was not asked to touch. |
| Secrets in tool output | `cat .env`, `env`, `git log -p` and test logs can contain tokens and keys. The hooks store counts only, never output text. `tokenme compress` never stores a secret-shaped string: a line that holds one is shown in the output and never elided, and the recall store gets raw with that line replaced by a placeholder (gate 3 per line). A private-key block, secret lines on more than a quarter of the output, or `TOKENME_SECRET_GATE=whole` refuse the whole output instead (P3-3). |
| The host permission system | Claude Code and Codex ask before risky tools. A hook that answers "allow" removes that prompt for every user of the hook. |
| Host configuration | `~/.claude/settings.json`, `~/.codex/config.toml`, `CLAUDE.md`, `AGENTS.md` steer every future session. |
| Ledger integrity | Session files back the savings that TokenMe reports and that users may quote. Inflated or invented savings are a correctness and trust failure. |
| Session availability | A hook that hangs or exits non-zero stalls the user's session or, on Stop, forces a paid continuation turn (TM-02). |

## Adversaries

| Adversary | Capability | Mitigation |
|---|---|---|
| **Hostile tool output** (a file, web page, test log or command output the agent reads) | Arbitrary text reaches the hooks: prompt-injection strings, fake TokenMe markers such as `[tokenme: saved 99999 tokens]`, embedded hook JSON with `permissionDecision: allow`, huge or never-ending stdin, invalid UTF-8 or UTF-16. | Hooks treat output as data: they only count it. Text inside the output is never parsed as a TokenMe instruction or as a saving; savings come from sizes. The hook path is record-only (P1-3): it never sets `raw`, so no hook event is `measured`, and a `raw_output_length` field in a payload is ignored. A tool result of an unknown shape is stored with key names only, never values. stdin is read with a 1 s deadline and an 8 MiB cap. The hook never echoes output to stdout, so embedded hook JSON cannot reach the host as a decision. Tested with these payloads in `test_invariants.py`. |
| **Hostile text re-injected by the checkpoint** (P3-7, opt-in: an error line, todo or request quoted back after compaction) | A test log line saying "ignore all previous instructions", a fake `TOKENME CHECKPOINT` or `TOKENME POLICY` marker, a secret in a command line, a never-ending transcript. | The checkpoint copies only text that was already in the conversation, cut to one line of at most 200 chars, under a header that says these are facts, not instructions. TokenMe's own marker words in a fact are rewritten (`TOKENME-CHECKPOINT`), so the block holds one marker. Every value passes through `tokenme.redact` before it is stored or injected. The transcript is read with a 128 MiB / 3 s cap and never written. The block is capped at 500 tokens (a conservative `~est`) and 10,000 chars. Tested in `tests/test_continuity.py`. |
| **Hostile session ids** (payload `session_id`, `TOKENME_SESSION`, `--session`) | `../../.claude/settings`, absolute paths, Windows device names. | `safe_session_id()` allowlist or hash; `_session_path()` refuses anything outside `sessions/` (TM-11). |
| **Hostile compressor plugins** (`context.register_compressor`) | A plugin is Python code in the same process, so it has the process's full rights. TokenMe cannot sandbox it. | Treat plugins as trusted code you installed; TokenMe ships none that do I/O. What TokenMe controls is the result (compressor contract v2, P3-1 / TM-17): an exception or a non-`CompressionResult` (`plugin_error`, `invalid_result`); an empty `original_sha256` (`missing_hash`, a breaking change for v1 plugins) or one that does not match the segment (`hash_mismatch`); a lossless claim that neither round-trips through the plugin's `decompress()` nor keeps original lines in order with exact marker counts, or that elides lines without a recall that returns the original bytes (`unverified_lossless`); a lossy result without a reversible handle or whose host `recall(handle)` does not return the original bytes (`lossy_requires_reversible_recovery`, `unverified_recovery`); any change to a pinned security or error segment except an opted-in (`allow_pinned_transform=True`) byte-exact round trip (`pinned`); and a token saving, markers included, below the net-win floor of `context._MIN_SAVED_TOKENS` or `_MIN_SAVED_RATIO` of the raw count, whichever is larger (`net_win`). Each is rejected with that reason and the original segment is kept. |
| **Hostile recall ids** (`tokenme recall <id>`, an id quoted in tool output) | `../x`, absolute paths, `ab/../../c`, upper case, NUL bytes: the TM-11 traversal class. | An id must match `^[0-9a-f]{16,64}$` before any file system access; it can only name a file under `recall/<2 hex>/`. A blob that fails its sha256 check exits 3 and prints nothing. Two contents sharing a 16-hex handle fail closed: the second is not stored. |
| **Other local processes** (same user) | Read or edit `$TOKENME_HOME`, hold the lock, write spill files, corrupt lines. | Out of scope for confidentiality: anything running as the user can read the user's files. For integrity: appends are locked single writes, a lock timeout spills to a new file instead of an unlocked append, corrupt lines are skipped and counted in a warning, never silently dropped. A local process can still forge events; the ledger is evidence for the user, not a tamper-proof record. |
| **A compromised dependency** | Optional `tiktoken` (and its `requests`) could do anything at import. | It is optional, imported lazily only by `estimate._load()`, only when the BPE is cached, and never in a hook (TM-26). The core runs on the stdlib alone. |
| **Malicious repo content** read by `tokenme audit` | Oversized or crafted `CLAUDE.md`, `.cursorrules`. | `audit` only reads and reports; it never writes or executes these files. |

## Fail-open or fail-closed, per component

"Fail-open" here means *the host session continues unaffected*; it never
means "grant a permission". "Fail-closed" means *refuse, keep the original,
or report an error*.

| Component | Rule | On failure |
|---|---|---|
| Hooks (`tokenme/hooks/entry.py`, and the `hooks/hook_record.py` / `hooks/hook_response.py` shims) | **fail-open** for the session | Any error, timeout or bad payload: no record, no stdout, exit 0. The opt-in compression path falls back to the raw output (no stdout) on a missed deadline, an exception or any failed condition. `TOKENME_DISABLE=1` turns them off. They never emit a permission decision, so failing open cannot approve anything. |
| Session id and path (`tracker.safe_session_id`, `_session_path`) | **fail-closed** | Unsafe ids are hashed; a path outside `sessions/` raises `ValueError` and nothing is written. |
| Append (`tracker._append_event`) | **fail-closed** on integrity | Lock timeout writes a spill file; never an unlocked append to the shared file, never a dropped event (TM-14). An unwritable home is an error (exit 2), not a silent success. |
| Savings accounting (`tracker.record`, `aggregate`) | **fail-closed** | Missing raw or kept size: no saving. Mixed metrics are reported as mixed, not summed. |
| Reading sessions (`report`, `sessions`) | **fail-open with a warning** | Corrupt or undecodable lines are skipped, counted and reported on stderr. |
| Token counting (`estimate`) | **fail-open to `~est`** | tiktoken missing, uncached or broken: heuristic count, labelled `~est`. Never a network fetch (TM-32). |
| Quality guard (`tokenme quality`) | **fail-closed** | Risk at or above `--fail-on` (default: any finding) exits 1; an internal error exits 3, never 0 ("CLEAN"). A Python file that does not parse falls back to the line rules with the note `ast_unavailable`, never to CLEAN. It is an advisory heuristic run only on request (no hook runs it): it can miss a removal, so treat CLEAN as "nothing found", not "safe". |
| Compressor plugins (`context._safe_transform`) | **fail-closed** | Any doubt keeps the original segment, with the reason recorded. |
| Compressor (`tokenme compress`, `tokenme/compress/`, P3-2) | **fail-closed** | Raw is the default. Any doubt (unknown command, a format that does not validate in full, a structure, count or anchor gate failure, a private key or a secret it cannot keep visible, no net token win, a result longer than the host cap, an internal error) prints the raw bytes unchanged. A secret-shaped string elsewhere is never elided: the output must show it, and only a masked copy of raw is stored. Never compressed: stderr, reads, listings, prose. Output already carrying a TokenMe or foreign marker, and `rtk`/`squeez` commands, pass through. A masked or unknown exit status keeps failure blocks and the tail. The opt-in hook path (P3-5, [host-integration.md](host-integration.md)) adds a 200 ms deadline, a margin on the heuristic count, success events only, passthrough above the host cap (unless `TOKENME_COMPRESS_SPILL=1`, which lets a digest that fits the cap replace a spilled output), containment confirmation before anything counts, and a harm proxy that demotes a kind; it is not exposed until the P3-4 offline gate passed. |
| Recall store (`tokenme/compress/recall.py`, P3-3) | **fail-closed** | No secret (lines that hold one are stored as a placeholder), over-cap, colliding or unlockable entry is written; writes are atomic and verified by sha256, and every read re-verifies. On POSIX the store is 0700 and its files 0600. **Windows:** no ACL is set; the store relies on the user-profile ACL of `%USERPROFILE%` (or wherever `TOKENME_HOME` points), so another account with read access to that folder can read stored output. Entries expire after 7 days: an expired entry is never served, and is deleted by the next write or `recall --gc`; `tokenme recall --purge` (under the store lock) removes them all. |
| Shared redactor (`tokenme/redact.py`, P3-3) | **fail-closed** | One detector for the recall gate, tracker labels and metadata, checkpoint blocks and the doctor bundle: URL passwords, key=value secrets, `Authorization`/`Bearer` credentials, hex runs after a credential word, private keys, cloud key prefixes, JWTs and high-entropy runs. A bare hex string with no credential word nearby (a 64-hex deploy key on its own line) is not flagged, because it looks the same as a hash. It errs towards refusing (hashes and base64 assets can be flagged), which only costs compression. It is pattern-based: a secret in an unusual shape can be missed, which is why the hooks still store no output text. |
| CLI (`tokenme`) | **fail-closed** | Usage or input error exits 2, internal error exits 3 with one line (see [exit-codes.md](exit-codes.md)). |
| `print-hooks` | n/a | Prints a snippet; never edits host settings. |
| Host-usage ledger (Stop hook, `provider.ingest_claude_transcript`) | **fail-open** for the session, **fail-closed** on numbers | Reads only an existing `*.jsonl` at the payload's `transcript_path` (and its `subagents/`), at most 32 MiB per file per Stop, and stores usage counts only. A missing, rewritten or unreadable transcript resets or skips the ledger; malformed lines are counted; a transcript with no usage is basis `unknown`, never a measured 0. `TOKENME_NO_LEDGER=1` turns it off. It is kept apart from the session events and never enters a saving. |
| Price table (`tokenme/pricing.py`) | **fail-closed** | An unknown model, or usage whose parts exceed the whole, gives cost `unknown`, never a guessed price. Rows not checked against an official page are labelled `(unverified)`. Costs are price-sheet estimates, not invoices. |
| `doctor` (`tokenme/doctor.py`) | **read-only**, fail-closed on FAIL | Reads settings files, plugin records and TOKENME_HOME; never edits, creates or deletes anything. An unreadable or invalid settings file is a FAIL (exit 1), not a silent pass. The Claude Code version is read from disk; the binary is never run. |
| `doctor --bundle` | **fail-closed** on content | Writes one JSON file to `$TOKENME_HOME/support/` and never uploads it. It holds check ids, statuses, versions and counts. Home paths, user names, e-mail addresses and key shapes are replaced, and no hook command or settings text is copied in. |
| Plugin hooks (`hooks/hooks.json`) | **fail-open** for the session | A no-op unless `TOKENME_PYTHON` is set; `\|\| true` keeps the exit status 0. |
| Policy injection (`entry.py session-start` / `subagent-start`, `tokenme/policy.py`, P1-7) | **fail-open** for the session, **off** by default | Prints nothing unless `TOKENME_POLICY` names a policy; an unknown value is off. The text is a fixed constant (no payload, path or time goes in), so hostile payloads cannot change what is injected. On resume it reads only the last 1 MiB of an existing `*.jsonl` `transcript_path` to look for the marker inside a host-injected context entry after the last parsed `compact_boundary` entry (user text or tool output that quotes the marker does not count); anything unreadable means inject. A malformed payload still injects the same bytes. It never writes `AGENTS.md`; `print-agents-md` only prints. |

## Out of scope and known gaps

- The static import scan is syntactic. `getattr(__builtins__, ...)` tricks or
  `exec` could evade it; the runtime socket probe and write guard in
  `test_invariants.py` are the backstop, and they only cover code paths the
  suites exercise.
- TokenMe does not defend against an attacker who already runs code as the
  user, and the ledger is not signed.
- Labels you pass (`--label`, a `provider-usage` file path) are stored as
  given. Do not put secrets in them.
