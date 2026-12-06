[CmdletBinding()]
param(
    [ValidateSet("deterministic", "real")]
    [string]$Mode = "deterministic"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $RepoRoot
$EvidenceRoot = Join-Path (Join-Path $RepoRoot "eval") ".m12e-acceptance"
New-Item -ItemType Directory -Path $EvidenceRoot -Force | Out-Null
$RunId = Get-Date -Format "yyyyMMdd-HHmmss"
$EvidencePath = Join-Path $EvidenceRoot "$Mode-$RunId.json"
$RunLog = [System.IO.Path]::ChangeExtension($EvidencePath, ".run.log")

if ($Mode -eq "real") {
    $Acknowledgement = Read-Host "Type AUTHORIZE M12E REAL COMPUTER ACTIONS only if you own and authorize each exact target/action"
    if ($Acknowledgement -cne "AUTHORIZE M12E REAL COMPUTER ACTIONS") {
        throw "Real acceptance cancelled; no computer action was attempted."
    }
    @{
        milestone = "M12-E"
        mode = "real"
        result = "BLOCKED"
        target = "not-selected"
        real_actions_performed = $false
        block_reasons = @("isolated browser automation unavailable", "voice-bound action confirmation unavailable")
        timestamp_utc = [DateTime]::UtcNow.ToString("o")
    } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $EvidencePath -Encoding utf8
    throw "Real acceptance is blocked: isolated browser automation and voice-bound action confirmation are not implemented. No action was attempted."
}

Write-Host "M12-E deterministic acceptance"
Write-Host "Evidence: $EvidencePath"
Write-Host "No desktop, browser, model, Docker, external service, or personal data is accessed."
& python -m unittest tests.test_m12e_personal_assistant tests.test_m12e_http -v 2>&1 | Tee-Object -FilePath $RunLog
$ExitCode = $LASTEXITCODE
if ($ExitCode -ne 0) { exit $ExitCode }
$Evidence = @{
    milestone = "M12-E"
    mode = "deterministic"
    result = "PASS"
    tests = "tests.test_m12e_personal_assistant tests.test_m12e_http"
    real_actions_performed = $false
    coverage = @("scoped tasks and reminders", "authenticated HTTP", "digest-bound app/UI dispatch contract",
        "Windows UIA structured operation contract", "mission workflow proposal", "cancellation and restart recovery")
    limitations = @("real Windows app/UI actions not run", "isolated browser runtime unavailable",
        "voice-bound action confirmation unavailable", "background notifications unavailable")
}
$Evidence | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $EvidencePath -Encoding utf8
Write-Host "Deterministic acceptance passed."
