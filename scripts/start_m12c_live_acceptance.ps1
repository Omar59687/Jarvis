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
$LlamaProcessStarted = $false
$PresetPath = Join-Path $env:TEMP ("jarvis-m12c-qwen-" + [guid]::NewGuid().ToString("N") + ".ini")
$LlamaStdout = Join-Path $env:TEMP ("jarvis-m12c-llama-" + [guid]::NewGuid().ToString("N") + ".out.log")
$LlamaStderr = Join-Path $env:TEMP ("jarvis-m12c-llama-" + [guid]::NewGuid().ToString("N") + ".err.log")
$LlamaStdoutTask = $null
$LlamaStderrTask = $null
$LlamaLogsSaved = $false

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

function Save-LlamaDiagnostics {
    if (-not $LlamaProcess -or $LlamaLogsSaved) { return }
    if ($LlamaProcessStarted -and -not $LlamaProcess.HasExited) {
        $LlamaProcess.Kill()
        if (-not $LlamaProcess.WaitForExit(10000)) {
            throw "could_not_stop_diagnostic_llama_server"
        }
    }
    $LlamaProcess.Refresh()
    $stdout = if ($LlamaProcessStarted -and $LlamaStdoutTask) { $LlamaStdoutTask.Result } else { "" }
    $stderr = if ($LlamaProcessStarted -and $LlamaStderrTask) { $LlamaStderrTask.Result } else { "" }
    [System.IO.File]::WriteAllText($LlamaStdout, $stdout, [System.Text.UTF8Encoding]::new($false))
    [System.IO.File]::WriteAllText($LlamaStderr, $stderr, [System.Text.UTF8Encoding]::new($false))
    $script:LlamaLogsSaved = $true
}

function Write-SanitizedLlamaFailure([string]$Reason) {
    Save-LlamaDiagnostics
    $exitCode = if ($LlamaProcessStarted) { [string]$LlamaProcess.ExitCode } else { "not_started" }
    Write-Host "LLAMA_STARTUP_FAILURE=$Reason"
    Write-Host "LLAMA_PROCESS_EXIT_CODE=$exitCode"
    Write-Host "LLAMA_STDOUT_LOG=$LlamaStdout"
    Write-Host "LLAMA_STDERR_LOG=$LlamaStderr"
    $raw = ""
    if (Test-Path -LiteralPath $LlamaStderr) {
        $raw += [System.IO.File]::ReadAllText($LlamaStderr)
    }
    if (Test-Path -LiteralPath $LlamaStdout) {
        $raw += "`n" + [System.IO.File]::ReadAllText($LlamaStdout)
    }
    $safe = $raw.Replace($QwenModelPath, "<QWEN_MODEL_PATH>").Replace($PresetPath, "<PRESET_PATH>")
    if ($safe.Length -gt 4000) { $safe = $safe.Substring(0, 4000) }
    if (-not $safe.Trim()) { $safe = "<no startup text captured; inspect the preserved log files>" }
    Write-Host "SANITIZED_LLAMA_STARTUP_OUTPUT:"
    Write-Host $safe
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
    $ParsedLlamaArgs = ConvertFrom-Json -InputObject $LlamaArgsJson
    if ($ParsedLlamaArgs -isnot [System.Array]) {
        throw "llama-server argument profile did not produce an argument array"
    }
    # Windows PowerShell 5.1 emits a top-level JSON array as one nested
    # System.Object[] pipeline object. Cast explicitly to flatten its elements.
    $LlamaArgs = [string[]]$ParsedLlamaArgs
    # ConvertFrom-Json in Windows PowerShell 5.1 can return a top-level JSON
    # array as one nested pipeline object; the explicit string[] cast above
    # flattens it before each individual argument is quoted for ProcessStartInfo.
    $LlamaArguments = (($LlamaArgs | ForEach-Object { Quote-WindowsArgument ([string]$_) }) -join " ")
    $LlamaStartInfo = New-Object System.Diagnostics.ProcessStartInfo
    $LlamaStartInfo.FileName = $LlamaServerExe
    $LlamaStartInfo.Arguments = $LlamaArguments
    $LlamaStartInfo.UseShellExecute = $false
    $LlamaStartInfo.CreateNoWindow = $true
    $LlamaStartInfo.RedirectStandardOutput = $true
    $LlamaStartInfo.RedirectStandardError = $true
    $LlamaProcess = New-Object System.Diagnostics.Process
    $LlamaProcess.StartInfo = $LlamaStartInfo
    if (-not $LlamaProcess.Start()) {
        Write-SanitizedLlamaFailure "process_start_returned_false"
        throw "llama-server process did not start"
    }
    $LlamaProcessStarted = $true
    $LlamaStdoutTask = $LlamaProcess.StandardOutput.ReadToEndAsync()
    $LlamaStderrTask = $LlamaProcess.StandardError.ReadToEndAsync()

    $RouterReady = $false
    $RouterFailure = $null
    $RouterDeadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $RouterDeadline -and -not $RouterReady) {
        if ($LlamaProcess.HasExited) {
            $LlamaProcess.WaitForExit()
            Write-SanitizedLlamaFailure "process_exited_before_router_ready"
            throw "llama-server exited before router readiness"
        }
        try {
            $catalog = Invoke-RestMethod -Uri "http://127.0.0.1:1236/models" -TimeoutSec 2
            if ($catalog.data -is [array]) {
                $modelStatuses = @($catalog.data | ForEach-Object {
                    $statusValue = $_.status.value
                    if ($null -eq $statusValue) { $statusValue = [string]$_.status }
                    [string]$statusValue
                })
                $qwenEntry = $catalog.data | Where-Object { $_.id -eq "qwen3.5-4b" } | Select-Object -First 1
                $qwenState = $null
                if ($qwenEntry) {
                    $qwenState = $qwenEntry.status.value
                    if ($null -eq $qwenState) { $qwenState = [string]$qwenEntry.status }
                }
                $nonUnloadedCount = @($modelStatuses | Where-Object { $_ -ne "unloaded" }).Count
                if ($qwenEntry -and $qwenState -eq "unloaded" -and
                        $modelStatuses.Count -gt 0 -and $nonUnloadedCount -eq 0) {
                    $RouterReady = $true
                } elseif ($qwenEntry -and $qwenState -ne "unloaded") {
                    $RouterFailure = "qwen_model_state_not_unloaded:$qwenState"
                    break
                }
            }
        } catch {
            # Startup may need several short readiness requests; final failure
            # details are captured from the process streams below.
        }
        if (-not $RouterReady) { Start-Sleep -Milliseconds 200 }
    }
    if (-not $RouterReady) {
        $failureReason = if ($RouterFailure) { $RouterFailure } else { "router_readiness_timeout" }
        Write-SanitizedLlamaFailure $failureReason
        throw "llama-server router failed readiness without loading any model"
    }
    Write-Host "LLAMA_ROUTER_READY=True"
    Write-Host "LLAMA_MODEL=qwen3.5-4b"
    Write-Host "LLAMA_MODEL_STATE=unloaded"
    Write-Host "LLAMA_WEIGHTS_LOADED=False"
    Write-Host "LLAMA_STDOUT_LOG=$LlamaStdout"
    Write-Host "LLAMA_STDERR_LOG=$LlamaStderr"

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
    if ($LlamaProcess -and $LlamaProcessStarted) {
        if (-not $LlamaProcess.HasExited) {
            $LlamaProcess.Kill()
            $LlamaProcess.WaitForExit(10000) | Out-Null
        }
        if (-not $LlamaLogsSaved) {
            Save-LlamaDiagnostics
        }
    }
    if (Test-Path -LiteralPath $PresetPath) {
        Remove-Item -LiteralPath $PresetPath -Force
    }
    Pop-Location
}
