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
$LlamaStdout = Join-Path $env:TEMP ("jarvis-m12c-llama-" + [guid]::NewGuid().ToString("N") + ".out.log")
$LlamaStderr = Join-Path $env:TEMP ("jarvis-m12c-llama-" + [guid]::NewGuid().ToString("N") + ".err.log")

function Quote-WindowsArgument([string]$Value) {
    return '"' + $Value.Replace('"', '\"') + '"'
}

function Invoke-NativeCapture {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [switch]$UnquotedFirstArgument
    )
    # Capture native streams outside PowerShell's error stream, which otherwise
    # raises NativeCommandError in Windows PowerShell 5.1.
    $token = [guid]::NewGuid().ToString("N")
    $stdoutPath = Join-Path $env:TEMP ("jarvis-m12c-native-" + $token + ".out")
    $stderrPath = Join-Path $env:TEMP ("jarvis-m12c-native-" + $token + ".err")
    try {
        $quotedArguments = @()
        for ($i = 0; $i -lt $Arguments.Length; $i++) {
            if ($UnquotedFirstArgument -and $i -eq 0) {
                $quotedArguments += [string]$Arguments[$i]
            } else {
                $quotedArguments += Quote-WindowsArgument ([string]$Arguments[$i])
            }
        }
        $argumentLine = $quotedArguments -join " "
        $process = Start-Process -FilePath $FilePath -ArgumentList $argumentLine `
            -PassThru -Wait -NoNewWindow -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath
        $stdout = if (Test-Path -LiteralPath $stdoutPath) {
            [System.IO.File]::ReadAllText($stdoutPath)
        } else { "" }
        $stderr = if (Test-Path -LiteralPath $stderrPath) {
            [System.IO.File]::ReadAllText($stderrPath)
        } else { "" }
        if ($stdout.Length -gt 65536 -or $stderr.Length -gt 65536) {
            throw "native_command_output_limit"
        }
        return [pscustomobject]@{
            ExitCode = $process.ExitCode
            StdOut = $stdout
            StdErr = $stderr
        }
    } finally {
        Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    }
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

    $VersionResult = Invoke-NativeCapture -FilePath $LlamaServerExe -Arguments @("--version")
    $VersionOutput = $VersionResult.StdOut + "`n" + $VersionResult.StdErr
    if ($VersionResult.ExitCode -ne 0 -or
            $VersionOutput -notmatch "\bbuild\s+12843\b" -or
            $VersionOutput -notmatch "\b918fe468d\b") {
        throw "llama-server must be the verified M10 b12843 build"
    }

    # Check an already-running engine and cached image only; never start Docker
    # Desktop, pull an image, or change Docker/WSL settings.
    $DockerCommand = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $DockerCommand) { throw "Docker CLI is unavailable" }
    $DockerVersion = Invoke-NativeCapture -FilePath $DockerCommand.Source `
        -Arguments @("version", "--format", "{{.Server.Os}}")
    $DockerOs = $DockerVersion.StdOut.Trim()
    if ($DockerVersion.ExitCode -ne 0 -or $DockerOs -ne "linux") {
        throw "Docker Desktop Linux engine must already be running"
    }
    $PythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if (-not $PythonLauncher) { throw "Python launcher is unavailable" }
    $ImageResult = Invoke-NativeCapture -FilePath $PythonLauncher.Source `
        -Arguments @("-3.14", "-c", "from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE; print(PINNED_PYTHON_IMAGE)") `
        -UnquotedFirstArgument
    $ImageRef = $ImageResult.StdOut.Trim()
    if ($ImageResult.ExitCode -ne 0 -or -not $ImageRef) { throw "Could not read the pinned M09 image identity" }
    $ImageInspect = Invoke-NativeCapture -FilePath $DockerCommand.Source `
        -Arguments @("image", "inspect", $ImageRef, "--format", "{{json .RepoDigests}}")
    try { $ImageDigests = $ImageInspect.StdOut | ConvertFrom-Json } catch { $ImageDigests = @() }
    if ($ImageInspect.ExitCode -ne 0 -or @($ImageDigests) -notcontains $ImageRef) {
        throw "Pinned M09 Python image is not cached; this launcher will not pull or rebuild it"
    }

    $Memory = Get-CimInstance Win32_OperatingSystem
    $FreeRamBytes = [int64]$Memory.FreePhysicalMemory * 1024
    if ($FreeRamBytes -lt 4GB) {
        throw "M10 runtime admission requires at least 4 GiB free RAM before acceptance"
    }
    $NvidiaCommand = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if (-not $NvidiaCommand) { throw "NVIDIA VRAM telemetry is required; refusing acceptance" }
    $GpuResult = Invoke-NativeCapture -FilePath $NvidiaCommand.Source `
        -Arguments @("--query-gpu=memory.free,memory.used", "--format=csv,noheader,nounits")
    $Gpu = ($GpuResult.StdOut -split "\r?\n" | Where-Object { $_.Trim() } | Select-Object -First 1)
    if ($GpuResult.ExitCode -ne 0 -or -not $Gpu) { throw "NVIDIA VRAM telemetry is required; refusing acceptance" }
    $GpuValues = $Gpu -split ","
    if ($GpuValues.Count -ne 2 -or [int]$GpuValues[0].Trim() -lt 4096 -or [int]$GpuValues[1].Trim() -gt 1536) {
        throw "Qwen admission requires at least 4096 MiB free VRAM and no more than 1536 MiB external VRAM use"
    }

    # Refuse an occupied local inference port; do not stop or reuse an unknown process.
    $Probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 1236)
    try { $Probe.Start() } catch { throw "Local acceptance port 1236 is already in use; choose a safe idle configuration" }
    finally { $Probe.Stop() }

    $RenderIni = 'import sys; from jarvis_core.llamacpp import qwen4b_local_engineering_profile; print(qwen4b_local_engineering_profile().render_models_preset_ini(sys.argv[1]), end="")'
    $PresetResult = Invoke-NativeCapture -FilePath $PythonLauncher.Source `
        -Arguments @("-3.14", "-c", $RenderIni, $QwenModelPath) -UnquotedFirstArgument
    $PresetText = $PresetResult.StdOut
    if ($PresetResult.ExitCode -ne 0 -or -not $PresetText) { throw "Could not render the bounded M10 Qwen preset" }
    [System.IO.File]::WriteAllText($PresetPath, $PresetText, [System.Text.UTF8Encoding]::new($false))

    $RenderArgs = 'import json,sys; from jarvis_core.llamacpp import qwen4b_local_engineering_profile; print(json.dumps(qwen4b_local_engineering_profile().server_args(sys.argv[1], host="127.0.0.1", port=1236)))'
    $ArgsResult = Invoke-NativeCapture -FilePath $PythonLauncher.Source `
        -Arguments @("-3.14", "-c", $RenderArgs, $PresetPath) -UnquotedFirstArgument
    $LlamaArgsJson = $ArgsResult.StdOut.Trim()
    if ($ArgsResult.ExitCode -ne 0 -or -not $LlamaArgsJson) { throw "Could not render bounded llama-server arguments" }
    $LlamaArgs = @($LlamaArgsJson | ConvertFrom-Json)
    $LlamaArguments = (($LlamaArgs | ForEach-Object { Quote-WindowsArgument ([string]$_) }) -join " ")
    $LlamaProcess = Start-Process -FilePath $LlamaServerExe -ArgumentList $LlamaArguments `
        -PassThru -NoNewWindow -RedirectStandardOutput $LlamaStdout -RedirectStandardError $LlamaStderr
    Start-Sleep -Seconds 2
    if ($LlamaProcess.HasExited) { throw "llama-server exited during startup; inspect its temporary logs" }

    Write-Host "Preflight passed. Qwen remains no-autoload until Jarvis receives the plan request."
    Write-Host "Open http://127.0.0.1:$JarvisPort/ after Jarvis prints its one-use pairing code."
    Write-Host "Docker Desktop remains running after acceptance; stop it manually if desired."
    $PreviousErrorActionPreference = $ErrorActionPreference
    try {
        # Preserve interactive pairing output. In Windows PowerShell 5.1,
        # native stderr is non-terminating only while this preference is Continue.
        $ErrorActionPreference = "Continue"
        & $PythonLauncher.Source -3.14 -u -m prototypes.m03_b1.service `
            --port $JarvisPort `
            --provider llamacpp `
            --model qwen3.5-4b `
            --base-url http://127.0.0.1:1236 `
            --actor-id $PrincipalId `
            --database $DatabasePath `
            --min-free-ram-mib 2048 `
            --max-external-vram-mib 1536 `
            --m12c-live-acceptance
        $JarvisExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PreviousErrorActionPreference
    }
    if ($JarvisExitCode -ne 0) {
        throw "Jarvis acceptance service exited with a nonzero code"
    }
}
finally {
    if ($LlamaProcess -and -not $LlamaProcess.HasExited) {
        Stop-Process -Id $LlamaProcess.Id -Force
    }
    if (Test-Path -LiteralPath $PresetPath) {
        Remove-Item -LiteralPath $PresetPath -Force
    }
    foreach ($log in @($LlamaStdout, $LlamaStderr)) {
        if (Test-Path -LiteralPath $log) {
            Remove-Item -LiteralPath $log -Force
        }
    }
    Pop-Location
}
