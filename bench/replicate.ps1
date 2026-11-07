# Replication kit (P4-4): a thin wrapper around bench/replicate.py.
#
#   bench\replicate.ps1 --analysis-only [--replicator NAME --role SA --independence full]
#       regenerate every published bench/results/c1/<root>/report.json from the
#       redacted ledgers and compare sha256 (no network, no cost)
#   bench\replicate.ps1 --live --prereg P --binary CLI --result-root DIR
#       paid re-run with your own keys (needs TOKENME_BENCH_ALLOW_SPEND=1)
#   bench\replicate.ps1 --publish RAW_ROOT...    maintainer: write the redacted copy
#   bench\replicate.ps1 --check-log              check bench/REPLICATIONS.md
#
# Set $env:PYTHON to choose the interpreter (Python 3.10+); otherwise python3,
# then python, from PATH. Works on Windows PowerShell 5.1 and PowerShell 7.
# Exit codes are bench/replicate.py's: 0 match, 1 mismatch or leak, 2 usage
# error or not evaluable.

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$modes = @{ '--analysis-only' = 'analysis-only'; '--live' = 'live';
            '--publish' = 'publish'; '--check-log' = 'check-log' }

if ($args.Count -lt 1 -or -not $modes.ContainsKey([string]$args[0])) {
    [Console]::Error.WriteLine('usage: replicate.ps1 --analysis-only|--live|--publish|--check-log [ARGS]')
    exit 2
}
$mode = $modes[[string]$args[0]]
$rest = @()
if ($args.Count -gt 1) { $rest = $args[1..($args.Count - 1)] }

$py = $env:PYTHON
if (-not $py) {
    foreach ($cand in @('python3', 'python')) {
        # skip the Microsoft Store alias stubs, which open the Store instead of running
        $cmd = Get-Command $cand -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -notlike '*\WindowsApps\*' } | Select-Object -First 1
        if ($cmd) { $py = $cmd.Source; break }
    }
}
if (-not $py) {
    [Console]::Error.WriteLine('replicate.ps1: no Python found; set $env:PYTHON to a Python 3.10+ interpreter')
    exit 2
}
& $py -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("replicate.ps1: $py is older than Python 3.10")
    exit 2
}
& $py (Join-Path $here 'replicate.py') $mode @rest
exit $LASTEXITCODE
