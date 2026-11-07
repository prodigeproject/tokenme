# Python and platform support policy

This page says which interpreters and platforms TokenMe supports, how CI
tests them, and how the floor will move.

## Runtime floor

- **The `tokenme` package needs Python 3.8 or newer** (`requires-python = ">=3.8"`)
  and nothing outside the standard library. tiktoken is an optional extra.
- **The floor stays at 3.8 through v0.5.x.** For stdlib-only code that costs
  little. Every module with annotations starts with
  `from __future__ import annotations`, and `scripts/lint_source.py` rejects
  syntax newer than 3.8 (it parses with `ast.parse(feature_version=(3, 8))`).
  APIs added after 3.8 (for example `str.removeprefix`, `zoneinfo`,
  `ast.unparse`) must not be used at runtime. The lint checks syntax only, so
  the 3.8 CI cells are what catch an API slip.
- **The floor is reviewed at v0.6.** Any change gets one release of
  `DeprecationWarning` on the old interpreter first. CHANGELOG.md announces
  it.
- `bench/` is dev tooling. It may need Python 3.10+, and the runtime
  package never imports it.

## Tested set

| Interpreter | Status | CI |
|---|---|---|
| 3.8, 3.9, 3.10, 3.11, 3.12, 3.13, 3.14 | supported | gating on ubuntu, windows and macos |
| 3.15 (pre-release) | advisory | allowed to fail, ubuntu and windows |
| older than 3.8 | unsupported | none |

`.github/workflows/ci.yml` runs this matrix on every PR and push to main.
In each cell it runs `python -m unittest discover -s tests` and
`python -m tokenme selfcheck`, and it prints and asserts
`sys.version_info[:2]` so the log shows which interpreter actually ran.

**Status (2026-11-03): the workflows are written but CI has not run yet.**
Until a green run on 3.8 is linked here, "Python 3.8+" means "written and
linted for 3.8", not "tested on 3.8". Locally the suite runs on 3.12 and
3.13.

### macOS arm64 and old interpreters

Hosted macOS runners are arm64, and `actions/setup-python` may not have a
3.8 or 3.9 build for them. The job then falls back to python-build-standalone
via `uv python install`, in CI only. If neither works, the cell is listed
here as **not provided by runner**. It is not silently dropped.

## Other CI legs (see ci.yml and nightly.yml)

| Leg | Where | Gate |
|---|---|---|
| exact tokenizer (tiktoken) | ubuntu, windows x 3.8, 3.13 | every PR |
| network deny (whole suite, socket.connect and getaddrinfo raise) | 3 OS x 3.8, 3.13 | every PR |
| hook e2e through real shells, 2,000 fuzz payloads per shell | 3 OS x 3.8, 3.13 | every PR |
| launchers (`git ls-files --eol bin/tokenme` is `i/lf w/lf`; bash, PowerShell 5.1, pwsh 7, cmd) | 3 OS | every PR |
| concurrency stress, 16 processes x 400 events x 5 runs | ubuntu, windows x 3.13 | every PR |
| regression proof against v0.1.0 | ubuntu x 3.12 | every PR |
| source lint | ubuntu x 3.8, windows x 3.13 | every PR |
| hook latency p95 (100 ms Linux, 150 ms Windows) | ubuntu, windows x 3.13 | every PR |
| mutation ratchet (18 targeted mutants plus a seeded random sample) | ubuntu nightly, windows weekly x 3.12 | releases |
| long stress (10 runs) and a hostcheck snapshot per runner | nightly | informational |

The exact-tokenizer leg never downloads BPE files. It restores them from the
actions cache (key `tiktoken-bpe-v1`) and fails on a cache miss. The cache is
filled once by the manual `seed-tiktoken-cache.yml` workflow, the only
place they are downloaded. tiktoken checks each file's sha256.

Actions are pinned by major tag (`actions/checkout@v4`, `setup-python@v5`,
`cache@v4`, `upload-artifact@v4`, `astral-sh/setup-uv@v6`). Pinning them to
commit SHAs is a release-checklist item.

## Platforms and shells

- Windows 10/11 (PowerShell 5.1, pwsh 7, cmd, Git Bash), Linux (bash) and
  macOS (zsh, bash). WSL uses the Linux path. `bin/tokenme` is kept LF by
  `.gitattributes`, so a Windows checkout also works under WSL and Git Bash
  (TM-31).
- The launchers prepend to `PYTHONPATH` and keep what the caller had.
  `TOKENME_PYTHON` selects the interpreter. Otherwise `bin/tokenme` uses
  `python3`, then `python`, and `tokenme.ps1` and `tokenme.cmd` use `python`.
- Hook commands from `tokenme print-hooks` always use an absolute interpreter
  path. A relative name, the `py` launcher or a WindowsApps alias exits 2.

## Maintainer machine

Before any benchmark or test run that will be reported, the maintainer runs
`python scripts/hostcheck.py --assert-clean` and records the result in
`docs/RELEASE_CHECKLIST.md`. It is read-only. It exits 1 if the `py`
launcher's default interpreter is under a temp or scratchpad directory, or if
a registered PythonCore entry has no executable. Fixing that is an owner
action, for example `py uninstall 3.15` or `py install --refresh`.
