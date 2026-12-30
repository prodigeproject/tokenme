# tokenme launcher - Windows PowerShell
# Usage: .\bin\tokenme.ps1 <subcommand> [args...]
# PYTHONPATH is prepended, not replaced (TM-31). Interpreter: $env:TOKENME_PYTHON
# if set, else python.
$here = Split-Path -Parent $PSScriptRoot
if ($env:PYTHONPATH) { $env:PYTHONPATH = "$here;$env:PYTHONPATH" } else { $env:PYTHONPATH = $here }
$py = if ($env:TOKENME_PYTHON) { $env:TOKENME_PYTHON } else { "python" }
& $py -m tokenme @args
exit $LASTEXITCODE
