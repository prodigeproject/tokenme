# Exit codes and I/O contract

Every `tokenme` subcommand exits with one of four codes. Scripts and CI hooks
can rely on them.

| Code | Meaning | Examples |
|-----:|---------|----------|
| 0 | OK | `count`, `report`, `quality` with a CLEAN result |
| 1 | Quality risk found (`tokenme quality`: the highest finding severity is at or above `--fail-on`, default `low`, so any finding counts), a FAIL check (`tokenme doctor`), or an active TokenMe hook entry (`tokenme unhook --check`, the rollback check in docs/ROLLBACK.md). No other subcommand returns 1. | `quality --diff change.diff` that removes a validation call; `doctor` with a legacy v0.1.0 hook entry; `unhook --check` on a settings file that still runs TokenMe |
| 2 | Usage or input error | unknown flag, missing argument, file not found or unreadable, invalid value, a recall id that is not 16-64 lowercase hex characters or is unknown |
| 3 | Internal error (a bug in tokenme), or a corrupt recall entry | an unexpected exception inside a subcommand; a failed `selfcheck` assertion; `tokenme recall <id>` whose stored blob fails its sha256 check (nothing is printed on stdout) |

Errors print one line to stderr:

```
tokenme: error: does-not-exist.txt: No such file or directory
tokenme: error: internal error: RuntimeError: ... (rerun with --debug for a traceback)
```

`--debug` (before or after the subcommand) or `TOKENME_DEBUG=1` also prints
the Python traceback, followed by the same one-line error. The exit code
stays the same.

Writing to a pipe whose reader has gone away (`tokenme report | head -1`)
is not an error: tokenme stops writing and exits 0.

A session line that is valid JSON but has the wrong field types (for example
`"raw": "abc"` or `"kept": [1]`) is skipped and counted in `corrupt_lines`,
like an undecodable line; it never makes `report` or `sessions` fail.

Exit code 1 means a risk (or, for `doctor`, a FAIL check; for `unhook --check`, an active entry) was found and nothing else. A crash never returns 1,
so `tokenme quality ... || echo "review needed"` cannot mistake a traceback
for a finding.

`tokenme compress` always exits 0: when it cannot compress, it prints the raw
bytes unchanged. Use `--stats` to see the reason on stderr.

## Text encoding

- **Output.** stdout and stderr are always UTF-8 with `errors="replace"`,
  whatever the console or pipe encoding is. On Windows a piped stdout no
  longer crashes with `UnicodeEncodeError` on an emoji or non-cp1252 text.
- **Input.** Files and `-` (stdin) are read as bytes. A UTF-8 BOM or a
  UTF-16 LE/BE BOM picks the codec, and the BOM is stripped. Anything else is
  decoded as UTF-8. Invalid bytes become U+FFFD with a one-line
  `tokenme: warning:` on stderr. `\r\n` and `\r` are normalised to `\n`.
  Files written by PowerShell 5.1 `>` (UTF-16LE with a BOM) therefore read the
  same as their UTF-8 originals.
- **Provider logs.** `provider-usage` prints
  `tokenme: warning: no turns parsed ...` on stderr when a non-empty file
  yields zero `turn.completed` events. The same text is stored in
  `ledger.warnings` in `--json` output. The exit code is still 0.
