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
    $Acknowledgement = Read-Host "Type AUTHORIZE M12E REAL BROWSER TARGET only if you own or are explicitly authorized to test it"
    if ($Acknowledgement -cne "AUTHORIZE M12E REAL BROWSER TARGET") {
        throw "Real acceptance cancelled; no browser was started."
    }
    $Origin = Read-Host "Enter the exact previously authorized M12-D HTTPS origin (no path/query)"
    $StartUrl = Read-Host "Enter the exact HTTPS URL on that origin"
    if ([string]::IsNullOrWhiteSpace($Origin) -or [string]::IsNullOrWhiteSpace($StartUrl)) {
        throw "Real acceptance cancelled; no browser was started."
    }
    Write-Host "M12-E real isolated Chromium acceptance"
    Write-Host "Evidence: $EvidencePath"
    Write-Host "The page is untrusted data. Only the exact action you review and confirm will run."
    & python -m scripts.m12e_acceptance --mode real --origin $Origin --url $StartUrl --output $EvidencePath
    exit $LASTEXITCODE
}

Write-Host "M12-E deterministic acceptance"
Write-Host "Evidence: $EvidencePath"
Write-Host "No desktop, browser, model, Docker, external service, or personal data is accessed."
& python -m unittest tests.test_m12e_browser tests.test_m12e_personal_files `
    tests.test_m12e_personal_assistant tests.test_m12e_http -v 2>&1 | Tee-Object -FilePath $RunLog
$ExitCode = $LASTEXITCODE
if ($ExitCode -ne 0) { exit $ExitCode }
$Evidence = @{
    milestone = "M12-E"
    mode = "deterministic"
    result = "PASS"
    tests = "tests.test_m12e_browser tests.test_m12e_personal_files tests.test_m12e_personal_assistant tests.test_m12e_http"
    real_actions_performed = $false
    coverage = @("scoped tasks and reminders", "Playwright isolated-context policy contract",
        "origin, DNS pinning, cross-origin and WebSocket denial",
        "authenticated action review, click and one-use voice confirmation",
        "approved-root file/folder mutation and restart recovery",
        "native Windows reminder opt-in and deduplication",
        "Windows app/UI structured operation contract", "M08 mission plan proposal")
    limitations = @("live browser/Windows OS interactions not run", "real target actions require owner authorization",
        "same-user Windows reparse races are not OS-enforced; missions remain simulation-only")
}
$Evidence | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $EvidencePath -Encoding utf8
Write-Host "Deterministic acceptance passed."
