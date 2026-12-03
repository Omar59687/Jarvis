param(
    [Parameter(Mandatory = $true)][string]$LlamaServerExe,
    [Parameter(Mandatory = $true)][string]$QwenModelPath,
    [Parameter(Mandatory = $true)][string]$PrincipalId,
    [Parameter(Mandatory = $true)][string]$DatabasePath,
    [int]$JarvisPort = 8765
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot
$LlamaProcess = $null
$PresetPath = Join-Path $env:TEMP ("jarvis-m12c-qwen-" + [guid]::NewGuid().ToString("N") + ".ini")

function Quote-WindowsArgument([string]$Value) {
    return '"' + $Value.Replace('"', '\"') + '"'
}

try {
    if (-not (Test-Path -LiteralPath $LlamaServerExe -PathType Leaf)) {
        throw "llama-server executable path is unavailable"
    }
    if (-not (Test-Path -LiteralPath $QwenModelPath -PathType Leaf)) {
        throw "Qwen GGUF model path is unavailable"
    }
    if (-not (Test-Path -LiteralPath $DatabasePath -PathType Leaf)) {
        throw "Jarvis database path is unavailable"
    }

    $ModelHash = (Get-FileHash -LiteralPath $QwenModelPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ModelHash -ne "25082a7dd3776cc3c741c6347d3bd04523f05796607b3fbc32fa3a25dfa1418c") {
        throw "Qwen model SHA-256 mismatch; expected the M10-pinned Qwen 3.5 4B Q4_K_M model"
    }

    $VersionOutput = (& $LlamaServerExe --version 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0 -or $VersionOutput -notmatch "b12843") {
        throw "llama-server must be the verified M10 b12843 build"
    }

    # Check an already-running engine and cached image only; never start Docker
    # Desktop, pull an image, or change Docker/WSL settings.
    $DockerOs = (& docker version --format '{{.Server.Os}}' 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $DockerOs -ne "linux") {
        throw "Docker Desktop Linux engine must already be running"
    }
    $ImageRef = (& py -3.14 -c "from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE; print(PINNED_PYTHON_IMAGE)" | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $ImageRef) { throw "Could not read the pinned M09 image identity" }
    $ImageDigests = (& docker image inspect $ImageRef --format '{{json .RepoDigests}}' 2>$null | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or @($ImageDigests) -notcontains $ImageRef) {
        throw "Pinned M09 Python image is not cached; this launcher will not pull or rebuild it"
    }

    $Memory = Get-CimInstance Win32_OperatingSystem
    $FreeRamBytes = [int64]$Memory.FreePhysicalMemory * 1024
    if ($FreeRamBytes -lt 4GB) {
        throw "M10 runtime admission requires at least 4 GiB free RAM before acceptance"
    }
    $Gpu = (& nvidia-smi --query-gpu=memory.free,memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0 -or -not $Gpu) { throw "NVIDIA VRAM telemetry is required; refusing acceptance" }
    $GpuValues = $Gpu -split ","
    if ($GpuValues.Count -ne 2 -or [int]$GpuValues[0].Trim() -lt 4096 -or [int]$GpuValues[1].Trim() -gt 1536) {
        throw "Qwen admission requires at least 4096 MiB free VRAM and no more than 1536 MiB external VRAM use"
    }

    # Refuse an occupied local inference port; do not stop or reuse an unknown process.
    $Probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 1236)
    try { $Probe.Start() } catch { throw "Local acceptance port 1236 is already in use; choose a safe idle configuration" }
    finally { $Probe.Stop() }

    $RenderIni = 'import sys; from jarvis_core.llamacpp import qwen4b_local_engineering_profile; print(qwen4b_local_engineering_profile().render_models_preset_ini(sys.argv[1]), end="")'
    $PresetText = (& py -3.14 -c $RenderIni $QwenModelPath | Out-String)
    if ($LASTEXITCODE -ne 0 -or -not $PresetText) { throw "Could not render the bounded M10 Qwen preset" }
    [System.IO.File]::WriteAllText($PresetPath, $PresetText, [System.Text.UTF8Encoding]::new($false))

    $RenderArgs = 'import json,sys; from jarvis_core.llamacpp import qwen4b_local_engineering_profile; print(json.dumps(qwen4b_local_engineering_profile().server_args(sys.argv[1], host="127.0.0.1", port=1236)))'
    $LlamaArgsJson = (& py -3.14 -c $RenderArgs $PresetPath | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $LlamaArgsJson) { throw "Could not render bounded llama-server arguments" }
    $LlamaArgs = @($LlamaArgsJson | ConvertFrom-Json)
    $LlamaArguments = (($LlamaArgs | ForEach-Object { Quote-WindowsArgument ([string]$_) }) -join " ")
    $LlamaStdout = Join-Path $env:TEMP "jarvis-m12c-llama-server.out.log"
    $LlamaStderr = Join-Path $env:TEMP "jarvis-m12c-llama-server.err.log"
    $LlamaProcess = Start-Process -FilePath $LlamaServerExe -ArgumentList $LlamaArguments `
        -PassThru -NoNewWindow -RedirectStandardOutput $LlamaStdout -RedirectStandardError $LlamaStderr
    Start-Sleep -Seconds 2
    if ($LlamaProcess.HasExited) { throw "llama-server exited during startup; inspect its temporary logs" }

    Write-Host "Preflight passed. Qwen remains no-autoload until Jarvis receives the plan request."
    Write-Host "Start the dashboard at http://127.0.0.1:$JarvisPort/ after Jarvis prints its one-use pairing code."
    Write-Host "Docker Desktop remains running after this script; stop it manually after acceptance if desired."
    & py -3.14 -m prototypes.m03_b1.service `
        --port $JarvisPort `
        --provider llamacpp `
        --model qwen3.5-4b `
        --base-url http://127.0.0.1:1236 `
        --actor-id $PrincipalId `
        --database $DatabasePath `
        --min-free-ram-mib 2048 `
        --max-external-vram-mib 1536 `
        --m12c-live-acceptance
}
finally {
    if ($LlamaProcess -and -not $LlamaProcess.HasExited) {
        Stop-Process -Id $LlamaProcess.Id -Force
    }
    if (Test-Path -LiteralPath $PresetPath) {
        Remove-Item -LiteralPath $PresetPath -Force
    }
    Pop-Location
}
