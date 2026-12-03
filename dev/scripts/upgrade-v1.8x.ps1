# One-command Anvil v1.7x -> v1.8x upgrade wrapper (PowerShell 5.1+).
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
& $python (Join-Path $here "upgrade_to_v1_8x.py") @args
exit $LASTEXITCODE
