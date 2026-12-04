# Launch the supervised workspace stack (PowerShell equivalent of scripts/dev.sh):
#   127.0.0.1:9219  native Hermes dashboard
#   127.0.0.1:9220  Harness unified UI
#   127.0.0.1:9221  webhook / A2A / MCP gateway
#   127.0.0.1:9999  local A2A echo agent (agent card + JSON-RPC)
#   127.0.0.1:3030  screenpipe recorder (needs npx; health at /health)
#
# Lifecycle: screenpipe is a child of this shell. It stops when this shell exits (Ctrl+C or
# closing the terminal), together with the rest of the stack. It is not detached.
#
# The system-wide Hermes install (~\.hermes, %LOCALAPPDATA%\hermes, port 9119) is never touched:
# HERMES_HOME is forced inside this workspace and only the workspace venv is used.
[CmdletBinding()]
param(
    [switch]$Verify,
    [switch]$NoWait
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

$env:HERMES_HOME = Join-Path $Root ".hermes_home"
$env:HARNESS_WORKSPACE = $Root
$env:PYTHONPATH = if ($env:PYTHONPATH) { "$Root;$env:PYTHONPATH" } else { $Root }
if (-not $env:HARNESS_HERMES_PORT) { $env:HARNESS_HERMES_PORT = "9219" }
if (-not $env:HARNESS_UI_PORT) { $env:HARNESS_UI_PORT = "9220" }
if (-not $env:HARNESS_GATEWAY_PORT) { $env:HARNESS_GATEWAY_PORT = "9221" }

$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { return }
        $name, $value = $line.Split("=", 2)
        $name = $name.Trim()
        $value = $value.Trim().Trim('"').Trim("'")
        if (-not (Test-Path "Env:$name")) { Set-Item -Path "Env:$name" -Value $value }
    }
}

# MSYS2-provided CLI integrations (task in usr\bin, sqlcipher in ucrt64\bin). Appended, never
# prepended, so MSYS2 coreutils cannot shadow the Windows tools.
$Msys2Root = if ($env:MSYS2_ROOT) { $env:MSYS2_ROOT } else { "C:\msys64" }
if (Test-Path $Msys2Root) {
    $env:PATH = "$env:PATH;$Msys2Root\usr\bin;$Msys2Root\ucrt64\bin"
}

$Venv = Join-Path $Root ".venvs\core"
$Py = Join-Path $Venv "Scripts\python.exe"
$Hermes = Join-Path $Venv "Scripts\hermes.exe"
if (-not (Test-Path $Py)) { throw "missing $Py - run scripts\bootstrap.ps1 first" }
if (-not (Test-Path $Hermes)) { throw "missing $Hermes - run scripts\bootstrap.ps1 first" }

$ResolvedHome = (Resolve-Path $env:HERMES_HOME).Path
$ExpectedHome = Join-Path $Root ".hermes_home"
if ($ResolvedHome -ne $ExpectedHome) {
    throw "HERMES_HOME resolved outside the workspace ($ResolvedHome)"
}

$LogDir = Join-Path $Root ".harness_state\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Test-Up([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        return $response.StatusCode -ge 200 -and $response.StatusCode -lt 500
    } catch {
        return $false
    }
}

function Test-PortFree([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(500)) { return $true }
        $client.EndConnect($async)
        return $false
    } catch {
        return $true
    } finally {
        $client.Close()
    }
}

$Started = New-Object System.Collections.Generic.List[System.Diagnostics.Process]

function Start-ServiceProcess {
    param([string]$Name, [string]$Port, [string]$HealthUrl, [string]$LogFile, [string[]]$Command)
    if (Test-Up $HealthUrl) {
        Write-Host "  $Name already running on :$Port (reusing)"
        return
    }
    if (-not (Test-PortFree ([int]$Port))) {
        throw "port $Port is held by another process; refusing to start $Name"
    }
    $exe = $Command[0]
    $arguments = @()
    if ($Command.Length -gt 1) { $arguments = $Command[1..($Command.Length - 1)] }
    $process = Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $Root `
        -RedirectStandardOutput $LogFile -RedirectStandardError "$LogFile.err" `
        -PassThru -NoNewWindow
    $Started.Add($process)
    Write-Host "  $Name -> :$Port (pid $($process.Id), log $LogFile)"
}

Write-Host "workspace: $Root"
Write-Host "HERMES_HOME: $env:HERMES_HOME"
Write-Host "python: $Py"

$HermesPort = [int]$env:HARNESS_HERMES_PORT
$UiPort = [int]$env:HARNESS_UI_PORT
$GatewayPort = [int]$env:HARNESS_GATEWAY_PORT
$ReadyTimeout = if ($env:HARNESS_READY_TIMEOUT) { [int]$env:HARNESS_READY_TIMEOUT } else { 240 }

try {
    Start-ServiceProcess -Name "hermes-dashboard" -Port $HermesPort `
        -HealthUrl "http://127.0.0.1:$HermesPort/" `
        -LogFile (Join-Path $LogDir "hermes-dashboard.log") `
        -Command @($Hermes, "dashboard", "--host", "127.0.0.1", "--port", "$HermesPort", "--no-open")

    Start-ServiceProcess -Name "gateway" -Port $GatewayPort `
        -HealthUrl "http://127.0.0.1:$GatewayPort/health" `
        -LogFile (Join-Path $LogDir "gateway.log") `
        -Command @($Py, "-m", "harness.gateway", "--host", "127.0.0.1", "--port", "$GatewayPort")

    Start-ServiceProcess -Name "harness-ui" -Port $UiPort `
        -HealthUrl "http://127.0.0.1:$UiPort/api/health" `
        -LogFile (Join-Path $LogDir "harness-ui.log") `
        -Command @($Py, "-m", "harness.ui.server", "--host", "127.0.0.1", "--port", "$UiPort")

    # Keeps the `a2a` integration active across restarts: the adapter needs the card.
    Start-ServiceProcess -Name "a2a-agent" -Port 9999 `
        -HealthUrl "http://127.0.0.1:9999/.well-known/agent-card.json" `
        -LogFile (Join-Path $LogDir "a2a-agent.log") `
        -Command @($Py, (Join-Path $Root "scripts\a2a_echo_agent.py"), "--port", "9999")

    # Keeps the `screenpipe` integration active across restarts: its row needs /health.
    $Npx = Get-Command npx.cmd -ErrorAction SilentlyContinue
    $ScreenpipeExpected = [bool]$Npx
    if ($ScreenpipeExpected) {
        Start-ServiceProcess -Name "screenpipe" -Port 3030 `
            -HealthUrl "http://127.0.0.1:3030/health" `
            -LogFile (Join-Path $LogDir "screenpipe.log") `
            -Command @($Npx.Source, "-y", "screenpipe@latest", "record")
    } else {
        Write-Host "  screenpipe skipped (npx not on PATH)"
    }

    Write-Host ""
    Write-Host "waiting for readiness..."
    $deadline = (Get-Date).AddSeconds($ReadyTimeout)
    while (-not ((Test-Up "http://127.0.0.1:$HermesPort/") -and
                 (Test-Up "http://127.0.0.1:$UiPort/api/health") -and
                 (Test-Up "http://127.0.0.1:$GatewayPort/health") -and
                 (Test-Up "http://127.0.0.1:9999/.well-known/agent-card.json") -and
                 ((-not $ScreenpipeExpected) -or (Test-Up "http://127.0.0.1:3030/health")))) {
        if ((Get-Date) -gt $deadline) {
            throw "stack did not become healthy in ${ReadyTimeout}s; check $LogDir"
        }
        Start-Sleep -Seconds 1
    }

    Write-Host ""
    Write-Host "Hermes dashboard : http://127.0.0.1:$HermesPort"
    Write-Host "Harness UI       : http://127.0.0.1:$UiPort"
    Write-Host "Gateway          : http://127.0.0.1:$GatewayPort"
    Write-Host "A2A agent        : http://127.0.0.1:9999"
    Write-Host "TUI approvals    : $Py -m harness.ui.tui --help"
    Write-Host ""

    if ($Verify) {
        & $Py (Join-Path $Root "scripts\verify_ui.py")
        if ($LASTEXITCODE -ne 0) { throw "verify_ui.py failed with exit $LASTEXITCODE" }
    }

    if ($Started.Count -eq 0) {
        Write-Host "nothing was started (all surfaces were already up)."
        exit 0
    }

    if (-not $NoWait) {
        Write-Host "press Ctrl+C to stop the processes started by this script."
        try {
            while ($true) {
                Start-Sleep -Seconds 2
                foreach ($process in $Started) {
                    if ($process.HasExited) {
                        throw "$($process.ProcessName) exited with code $($process.ExitCode); see $LogDir"
                    }
                }
            }
        } finally {
            foreach ($process in $Started) {
                if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
            }
        }
    }
} catch {
    foreach ($process in $Started) {
        if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
    }
    throw
}
