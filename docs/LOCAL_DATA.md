# Local data inventory

TokenMe has no telemetry and makes no network calls. Everything it stores is
listed here: where it is, what it contains, how long it is kept and how to
remove it. `tests/test_invariants.py::test_local_data_doc` checks that every
path the CLI and hook suites write matches a row of the tables below, so a
new file cannot appear without an entry here.

## Where

`$TOKENME_HOME` is the `TOKENME_HOME` environment variable, or
`~/.tokenme` when it is unset (`%USERPROFILE%\.tokenme` on Windows). `<sid>`
is a session id that passed `tracker.safe_session_id()`: it matches
`[A-Za-z0-9_-]{1,64}`, or it is `h-<sha256[:16]>` of the original id, or
`day-YYYYMMDD` when no session id is known. So no session file can be
written outside `$TOKENME_HOME/sessions/` (TM-11).

## Files TokenMe writes

| Path | Written by | Content class | Retention | Remove with |
|---|---|---|---|---|
| `$TOKENME_HOME/` | first write | directory | until you delete it | delete the folder |
| `$TOKENME_HOME/sessions/` | first event | directory | until you delete it | delete the folder |
| `$TOKENME_HOME/sessions/<sid>.jsonl` | `record`, `compare`, `provider-usage --record`, both hooks | one JSON event per line: timestamps, kind, layer, token counts (raw, kept, saved), metric, method, measurement status, a label of at most 200 chars, and metadata (char and byte counts, provider usage fields; for a `policy_injection` event the policy id, marker, event and source; `skipped_foreign_transform` when another tool already rewrote a shell result; `recall_of` when a Bash call was `tokenme recall <id>`; with `TOKENME_COMPRESS=bash` the `compress_skip` reason, and for a rewrite its transform id, tool_use_id, kind, recall id, raw/kept/marker token counts, counterfactual label and 12-hex hashes of the rewrite's lines, never the text) | kept until purged; never deleted implicitly | `tokenme purge --older-than DAYS [--session ID]` |
| `$TOKENME_HOME/sessions/<sid>.lock` | every append, `purge`, `sessions --compact` | empty lock sidecar (0 bytes); holds no data | not removed by `purge` | delete it while no TokenMe process runs |
| `$TOKENME_HOME/sessions/<sid>.spill-<pid>-<ns>.jsonl` | an append that could not take the lock within 3 s | the same events as the session file | until compacted or purged | `tokenme sessions --compact` folds it in; `tokenme purge` removes old ones |
| `$TOKENME_HOME/sessions/<sid>.spill-<pid>-<ns>.jsonl.compacting` | `sessions --compact`, briefly | a claimed spill file | removed by the same run; an interrupted run's leftovers are folded in by the next one | `tokenme sessions --compact`; `tokenme purge` |
| `$TOKENME_HOME/ledger/` | the Stop hook, first time it reads a transcript | directory | until you delete it | delete the folder |
| `$TOKENME_HOME/ledger/<sid>.json` | the Stop hook (P1-4) | host-usage ledger state: per transcript file a byte offset and line counters, and per Claude message id the model name, a sidechain flag and the usage counts (input, 5m/1h cache writes, cache reads, output, thinking). No message text, no transcript path (only a 16-hex hash of it) | until you delete it (`purge` does not touch it) | delete the file; `TOKENME_NO_LEDGER=1` stops new ones |
| `$TOKENME_HOME/ledger/<sid>.lock` | the Stop hook | empty lock sidecar (0 bytes) | until you delete it | delete it while no TokenMe process runs |
| `$TOKENME_HOME/ledger/<sid>.json.tmp-<pid>` | the Stop hook, briefly | the new ledger state before it is renamed over `<sid>.json` | renamed in the same call | automatic |
| `$TOKENME_HOME/routing_feedback.jsonl` | `route-feedback` (and `router.record_feedback()`) | one JSON line per route outcome: timestamp, route key, outcome, turn/retry counts, quality flag, total tokens, a label of at most 200 chars | until you delete it | delete the file (no purge command yet) |
| `$TOKENME_HOME/support/` | `doctor --bundle` | directory | until you delete it | delete the folder |
| `$TOKENME_HOME/support/doctor-<utc>-<pid>.json` | `doctor --bundle` only (plain `doctor` writes nothing) | redacted support bundle: check ids, statuses and titles, versions, counts and schema-error counts; the home path, user name, e-mail addresses and key-shaped strings are replaced, and no hook command or settings content is included. Never uploaded | until you delete it | delete the file |
| `$TOKENME_HOME/recall/` | `compress`, first lossy result (P3-3) | directory, 0700 on POSIX | until you delete it | `tokenme recall --purge` empties it |
| `$TOKENME_HOME/recall/.lock` | `compress`, `recall --gc` | empty lock sidecar (0 bytes); holds no data | until you delete it | delete it while no TokenMe process runs |
| `$TOKENME_HOME/recall/<xx>/` | `compress` | directory named by the first 2 hex characters of the sha256, 0700 on POSIX | removed by `recall --gc` / `--purge` when empty | `tokenme recall --purge` |
| `$TOKENME_HOME/recall/<xx>/<sha256>.bin` | `compress`, only for a lossy result that passed every gate | **the raw tool output, byte-exact**, so `tokenme recall <id>` can restore the elided lines. A line in which `tokenme.redact` finds a secret shape is stored as a placeholder instead (that line is always shown in the compressed output, never elided); the whole output is not stored when it holds a private key, or with `TOKENME_SECRET_GATE=whole`. Secret shapes are URL passwords, key=value secrets, `Authorization`/`Bearer` credentials, hex runs after a credential word, private keys, cloud keys, JWTs and high-entropy runs. Detection is pattern-based, so an unusual shape can still be stored. 0600 on POSIX; on Windows the user-profile ACL applies | 7 days from creation (`TOKENME_RECALL_TTL_DAYS`); at most 8 MiB per entry and 256 MiB in total, least recently used evicted first (`TOKENME_RECALL_ITEM_MAX`, `TOKENME_RECALL_MAX_BYTES`) | `tokenme recall --gc` (expired), `tokenme recall --purge` (all) |
| `$TOKENME_HOME/recall/<xx>/<sha256>.meta` | `compress`; its mtime is updated by `recall` | JSON: sha256, size, creation time. Its mtime is the last access, used for LRU eviction | removed with its `.bin` | as above |
| `$TOKENME_HOME/recall/<xx>/.tmp-*` | `compress`, briefly | an entry being written before it is renamed into place | renamed or removed in the same call; `recall --gc` removes leftovers older than an hour | automatic |
| `$TOKENME_HOME/compress_state.json` | the `post-tool-use` hook, only with `TOKENME_COMPRESS=bash` (P3-5) | harm-proxy state: per compressed kind the rewrite and harm counts and a demoted flag; per session (at most 64) the last 3 Bash calls as 12-hex hashes of the whitespace-normalised command (never its text) and the transform and recall ids of its rewrites; queued demotion notices | until you delete it | delete the file |
| `$TOKENME_HOME/compress_state.lock` | the same hook | empty lock sidecar (0 bytes) | until you delete it | delete it while no TokenMe process runs |
| `$TOKENME_HOME/.tmp-*` | the same hook, briefly | a new `compress_state.json` or `config.json` before it is renamed into place | renamed in the same call | automatic |
| `$TOKENME_HOME/config.json` | you; and the harm proxy, only when it demotes a kind (P3-5) | your settings. The proxy adds `"compress_kinds": {"<kind>": "demoted"}` and keeps every other key; set the value to `"enabled"` to restore the kind | until you delete it | edit or delete the file |
| `$TOKENME_HOME/state/` | the `pre-compact` hook, only with `TOKENME_CONTINUITY=1` (P3-7) | directory | until you delete it | delete the folder |
| `$TOKENME_HOME/state/<sid>.ckpt` | the same hook, at each compaction (overwritten) | checkpoint v2 JSON: the first user request (at most ~300 tokens), edited file paths, the 10 most recently read paths, the last 3 failing Bash commands with their exit code and up to 3 error lines each, the last TodoWrite list, recall ids, and the compaction trigger. Every value is one line passed through `tokenme.redact`. Read back by the SessionStart hook with `source: compact`; never written into the transcript | until you delete it (`purge` does not touch it) | delete the file or the folder; unset `TOKENME_CONTINUITY` to stop new ones |
| `$TOKENME_HOME/state/.tmp-*` | the same hook, briefly | a new checkpoint before it is renamed over `<sid>.ckpt` | renamed in the same call | automatic |
| `$TMPDIR/tmp*/**` | `selfcheck` | throwaway fixtures and a scratch session | removed when `selfcheck` exits | automatic |

`$TMPDIR` is Python's `tempfile.gettempdir()`.

**What is never stored:** file contents, prompts and model responses, and
tool output, with two exceptions: `tokenme compress` keeps the raw output of a
lossy result in the recall store above, and never when it looks like a secret;
and with `TOKENME_CONTINUITY=1` the checkpoint above keeps the first user
request, file paths, failing commands, error lines and todo texts (redacted).
Labels and metadata pass through `tokenme.redact` before they are written (P3-3). The hooks count their text and store only the counts, the tool
name, char/byte sizes, the channel names with their char counts (stdout,
stderr, file.content, ...), and the event that delivered the payload. A
tool result of an unknown shape is stored as kind `unrecognized_shape` with
its identifier-like key names only, never its values. Labels are the exception to watch: `--label`
text, and for `provider-usage --record` the input file path when no label
is given, are stored as you pass them.

## Files TokenMe reads but never writes

| File | Purpose |
|---|---|
| `$TOKENME_HOME/config.json` | optional settings you write yourself, e.g. `{"retention_days": 30}`; the P3-5 harm proxy also writes `compress_kinds` there (see above) |
| `tokenme/data/offline_gate.json` (inside the package) | the P3-5 hook and `print-hooks --compress`: the P3-4 offline-gate build flag |
| files you name on the command line | `count`, `compare`, `quality`, `audit`, `provider-usage`, `route --file` |
| `~/.claude/CLAUDE.md`, `~/.claude/memory.md`, `CLAUDE.md`, `.cursorrules`, `.kiro/steering/*.md`, `.github/copilot-instructions.md` | `tokenme audit` with no paths reads these if they exist |
| tiktoken's BPE cache (`TIKTOKEN_CACHE_DIR`, else `DATA_GYM_CACHE_DIR`, else `$TMPDIR/data-gym-cache`) | only when the optional `tiktoken` extra is installed |
| `~/.claude/settings.json`, `<project>/.claude/settings.json`, `<project>/.claude/settings.local.json`, `~/.codex/hooks.json`, `<project>/.codex/hooks.json`, `~/.claude/plugins/installed_plugins.json`, files passed with `--settings` | `tokenme doctor` (read-only checks of hook wiring) |
| `~/.local/share/claude/versions/`, the npm `@anthropic-ai/claude-code/package.json` | `tokenme doctor` reads the Claude Code version from the install; it never runs the binary |
| the `transcript_path` of a Stop payload (a Claude Code `<session>.jsonl`) and its `<session>/subagents/*.jsonl` | the Stop hook folds new lines into `ledger/<sid>.json`, at most 32 MiB per file per Stop; only lines containing `"usage"` are parsed and only usage counts are kept. Off with `TOKENME_NO_LEDGER=1` |
| the `transcript_path` of a PreCompact payload | only with `TOKENME_CONTINUITY=1`: the `pre-compact` hook reads at most 128 MiB (3 s) and parses only lines holding a user message, a tool call or a tool result, to build `state/<sid>.ckpt`. It never writes the transcript |
| the `transcript_path` of a SessionStart payload with `source: resume` | only with `TOKENME_POLICY` set: the policy hook reads the last 1 MiB to see whether its marker is already in the resumed conversation; nothing from it is stored |
| `tokenme/data/price_table.json` (inside the package) | `tokenme ledger --cost` and `tokenme.pricing` |
| `tokenme/data/prompt_tokens.json` (inside the package) | `tokenme.router` at import: o200k counts of the compiled prompt strings (TM-19) |

TokenMe never writes `~/.claude/*`, `~/.codex/*`, `CLAUDE.md` or `AGENTS.md`.
`tokenme print-hooks` prints a settings snippet for you to paste, and
`tokenme doctor` prints the entries to delete; neither edits host settings.

## Paths you choose

These write where you tell them to, and nowhere by default:

- `route-feedback --path FILE` and the `TOKENME_ROUTING_FEEDBACK` variable
  move `routing_feedback.jsonl`.
- `TOKENME_HOME` moves everything in the first table.
- `tokenme ledger --transcript PATH` and `provider-usage FILE` read the file
  you name and write nothing.

## tiktoken and the network (TM-32)

tiktoken downloads its BPE file on a cold cache. TokenMe only loads an
encoding whose BPE file is already in tiktoken's cache; otherwise it counts
with the `~est` heuristic. It never triggers the download. If you want
`tiktoken:<enc>` counts, fetch the files once yourself, outside TokenMe:

```
python -c "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base')"
```

Set `TIKTOKEN_CACHE_DIR` to keep the cache somewhere other than the system
temp dir, which some systems clear. An empty `TIKTOKEN_CACHE_DIR` turns
tiktoken's cache off, so TokenMe then always uses `~est`.

When tiktoken is installed but the file is missing, the CLI prints one line
on stderr per process (`tokenizer ... not cached; counting with '~est'`).
Hooks never print it. `TOKENME_ENCODING` (default `o200k_base`) picks the
encoding for `tokenme count` and for model names the table does not know.

## Removing everything

Delete `$TOKENME_HOME` (default `~/.tokenme`) and, if you set them, the file
named by `TOKENME_ROUTING_FEEDBACK` and any `--path` feedback files. Remove
the hook entries you pasted into your host settings. TokenMe leaves nothing
else on disk.
