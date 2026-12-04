param(
    [string]$WorkDirectory = (Join-Path (Split-Path -Parent $PSScriptRoot) "eval\.m12c-acceptance")
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Get-Command python -ErrorAction Stop
& $python.Source (Join-Path $PSScriptRoot "m12c_acceptance.py") `
    --work-dir ([System.IO.Path]::GetFullPath($WorkDirectory))
exit $LASTEXITCODE
