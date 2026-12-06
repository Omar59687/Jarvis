[CmdletBinding()]
param(
    [ValidateSet("deterministic", "real")]
    [string]$Mode = "deterministic"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $RepoRoot

$EvidenceRoot = Join-Path (Join-Path $RepoRoot "eval") ".m12d-acceptance"
New-Item -ItemType Directory -Path $EvidenceRoot -Force | Out-Null
$RunId = Get-Date -Format "yyyyMMdd-HHmmss"
while ($true) {
    $EvidencePath = Join-Path $EvidenceRoot "$Mode-$RunId.json"
    if (-not (Test-Path -LiteralPath $EvidencePath)) { break }
    $RunId = "$RunId-$([Guid]::NewGuid().ToString('N').Substring(0,8))"
}
$RunLog = [System.IO.Path]::ChangeExtension($EvidencePath, ".run.log")

if ($Mode -eq "real") {
    $Acknowledgement = Read-Host "Type AUTHORIZE M12D REAL WEBSITE ACCESS only if you own or may test the target"
    if ($Acknowledgement -cne "AUTHORIZE M12D REAL WEBSITE ACCESS") {
        throw "Real acceptance cancelled; no target was contacted."
    }
    $StartUrl = Read-Host "Enter the exact HTTPS URL on the authorized public website (maximum 3 same-origin pages)"
    if ([string]::IsNullOrWhiteSpace($StartUrl)) {
        throw "Real acceptance cancelled; no target was contacted."
    }
    $Arguments = @("-m", "jarvis_core.m12d_acceptance", "--mode", "real",
        "--start-url", $StartUrl, "--output", $EvidencePath)
} else {
    $Arguments = @("-m", "jarvis_core.m12d_acceptance", "--mode", "deterministic",
        "--output", $EvidencePath)
}

Write-Host "M12-D $Mode acceptance"
Write-Host "Evidence: $EvidencePath"
Write-Host "Sealed holdouts are not read; protected verification fixtures are never sent to a model."
& python @Arguments 2>&1 | Tee-Object -FilePath $RunLog
$ExitCode = $LASTEXITCODE
if ($ExitCode -ne 0) {
    Write-Host "M12-D $Mode acceptance failed with exit code $ExitCode. See $RunLog"
    exit $ExitCode
}
Write-Host "Acceptance finished with exit code 0."
