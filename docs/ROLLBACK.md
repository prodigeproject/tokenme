# Rollback

Use this page when a TokenMe release misbehaves on a machine or a fleet: a
hook slows sessions down, a default that turned on after its gate passed
(tokenme/defaults.py) hurts a workload, or a release has to be withdrawn.
Each step stands on its own. Run them in order, and stop as soon as the
problem is gone.

`tests/test_rollback.py` runs the POSIX block below against a fixture install:
it executes every `export`, `tokenme`, `cp` and `mv` line and checks that no
TokenMe hook entry stays active and that `TOKENME_DISABLE` is honoured. The
`claude` and `pip` lines need a real host and a package index, so the test
skips them.

## 1. Kill switch (seconds, no restart)

`TOKENME_DISABLE=1` makes every TokenMe hook exit 0 without reading its input,
writing a record or printing anything. Set it in the environment Claude Code
or Codex starts from. A session that is already running keeps its old
environment, so restart it.

## 2. Remove the hook entries `print-hooks` produced

`tokenme unhook` prints a settings file with every TokenMe hook handler
removed. It never writes: you redirect the output and replace the file. Run
`tokenme doctor` first; it lists every settings file that holds TokenMe
entries (user, project and local Claude Code settings, and Codex's
`hooks.json`). Repeat the commands below for each of them.
`--disable-plugin` also sets `enabledPlugins` `tokenme@*` entries to false in
the printed copy.

## 3. Disable the plugin

`claude plugin disable tokenme@tokenme` turns the Claude Code plugin off; the
`--disable-plugin` copy from step 2 does the same in the settings file. This
host command is docs-derived and has not been run by TokenMe's tests.

## 4. Pin the previous release

Install the last good release line, for example `tokenme==0.4.*`, from the
same index you installed from. A wheel install's hooks keep pointing at the
installed `tokenme/hooks/entry.py`, so re-run `tokenme print-hooks` only if you
wired them again.

## POSIX shell (bash, zsh, Git Bash)

<!-- rollback-posix BEGIN -->

```text
export TOKENME_DISABLE=1
tokenme unhook --disable-plugin ~/.claude/settings.json > ~/.claude/settings.json.tokenme-off
cp ~/.claude/settings.json ~/.claude/settings.json.bak
mv ~/.claude/settings.json.tokenme-off ~/.claude/settings.json
tokenme unhook --check ~/.claude/settings.json
claude plugin disable tokenme@tokenme
python -m pip install "tokenme==0.4.*"
```

<!-- rollback-posix END -->

## Windows PowerShell

<!-- rollback-powershell BEGIN -->

```text
$env:TOKENME_DISABLE = "1"
[Environment]::SetEnvironmentVariable("TOKENME_DISABLE", "1", "User")
tokenme unhook --disable-plugin "$HOME\.claude\settings.json" | Out-File -Encoding ascii "$HOME\.claude\settings.json.tokenme-off"
Copy-Item "$HOME\.claude\settings.json" "$HOME\.claude\settings.json.bak"
Move-Item -Force "$HOME\.claude\settings.json.tokenme-off" "$HOME\.claude\settings.json"
tokenme unhook --check "$HOME\.claude\settings.json"
claude plugin disable tokenme@tokenme
python -m pip install "tokenme==0.4.*"
```

<!-- rollback-powershell END -->

The second line keeps the kill switch for new terminals; remove it with
`[Environment]::SetEnvironmentVariable("TOKENME_DISABLE", $null, "User")` once
the release is fixed. `tokenme unhook` prints ASCII-only JSON, so
`Out-File -Encoding ascii` writes it without the UTF-8 byte order mark that
`Set-Content -Encoding utf8` adds in Windows PowerShell 5.1 (a plain JSON
parser rejects a settings file that starts with one). On Windows,
`tests/test_rollback.py` runs this block's `tokenme`, `Out-File`,
`Copy-Item` and `Move-Item` lines in `powershell.exe` on a fixture install;
the `[Environment]` line (it writes the user's registry), `claude` and `pip`
lines are skipped there.

## Turning one default off instead

When only one feature is the problem, switch that one off and keep the rest:

| feature | off switch |
|---|---|
| policy injection | `TOKENME_POLICY=off` |
| Bash output compression | `TOKENME_COMPRESS=off` |
| compaction continuity | `TOKENME_CONTINUITY=0` |

An explicit value always wins over a gate-driven default.

## Afterwards

- `tokenme unhook --check <file>` exits 0 for every settings file, and
  `tokenme doctor` shows no TokenMe entry.
- Report the problem with `tokenme doctor --bundle` (paths are redacted)
  so the release can be fixed; the staged-release rules are in
  [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md).
