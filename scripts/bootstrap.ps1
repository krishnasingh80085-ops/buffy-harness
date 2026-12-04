# One-command bootstrap for the workspace Proactive Harness (PowerShell equivalent of
# scripts/bootstrap.sh). Creates an isolated copy of NousResearch/hermes-agent and everything it
# needs inside this workspace. The system-wide Hermes install (~\.hermes,
# %LOCALAPPDATA%\hermes, port 9119) is never read or modified.
[CmdletBinding()]
param(
    [switch]$SkipClone,
    [switch]$SkipDeps,
    [switch]$WithHeavy,
    [switch]$Verify
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

$UpstreamUrl = if ($env:HERMES_UPSTREAM_URL) { $env:HERMES_UPSTREAM_URL } else { "https://github.com/NousResearch/hermes-agent.git" }
$UpstreamRef = if ($env:HERMES_UPSTREAM_REF) { $env:HERMES_UPSTREAM_REF } else { "72568e58" }
$HermesSrc = Join-Path $Root "hermes-agent"
$env:HERMES_HOME = Join-Path $Root ".hermes_home"
$env:HARNESS_WORKSPACE = $Root

function Step([string]$Title) { Write-Host "`n== $Title" }

Step "checking python"
$PythonBin = $env:PYTHON
if (-not $PythonBin) {
    foreach ($candidate in @("python3.14", "python3.13", "python3.12", "python3", "python")) {
        $found = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($found) { $PythonBin = $found.Source; break }
    }
}
if (-not $PythonBin) { throw "no python interpreter found on PATH" }
& $PythonBin -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) { throw "python >= 3.11 is required" }
Write-Host "  $(& $PythonBin -V 2>&1) at $PythonBin"

Step "checking isolation"
$SystemHome = Join-Path $HOME ".hermes"
if ((Test-Path $SystemHome) -and ((Resolve-Path $SystemHome).Path -eq (Join-Path $Root ".hermes_home"))) {
    throw "workspace resolves onto the system ~/.hermes; choose another location"
}
Write-Host "  HERMES_HOME=$env:HERMES_HOME"

Step "upstream hermes-agent"
if (-not (Test-Path (Join-Path $HermesSrc ".git"))) {
    if ($SkipClone) { throw "$HermesSrc is missing and -SkipClone was given" }
    git clone --quiet $UpstreamUrl $HermesSrc
    if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
}
& git -C $HermesSrc rev-parse --verify --quiet "$UpstreamRef^{commit}" | Out-Null
if ($LASTEXITCODE -eq 0) {
    $head = (& git -C $HermesSrc rev-parse --short HEAD).Trim()
    $want = (& git -C $HermesSrc rev-parse --short $UpstreamRef).Trim()
    if ($head -ne $want) {
        & git -C $HermesSrc checkout --quiet $UpstreamRef
        if ($LASTEXITCODE -ne 0) { throw "git checkout $UpstreamRef failed" }
    }
}
Write-Host "  $((& git -C $HermesSrc rev-parse --short HEAD).Trim())"
$dirty = & git -C $HermesSrc status --short
if ($dirty) { Write-Warning "upstream worktree is dirty; harness code belongs in .\harness" }

Step "virtual environments"
foreach ($name in @("core", "ml-perception", "orchestration", "evals")) {
    $venv = Join-Path $Root ".venvs\$name"
    if (-not (Test-Path $venv)) {
        & $PythonBin -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "venv creation failed for $name" }
        Write-Host "  created .venvs\$name"
    } else {
        Write-Host "  .venvs\$name exists"
    }
}

$Py = Join-Path $Root ".venvs\core\Scripts\python.exe"
$Hermes = Join-Path $Root ".venvs\core\Scripts\hermes.exe"
if (-not (Test-Path $Py)) { $Py = Join-Path $Root ".venvs\core\bin\python" }
if (-not (Test-Path $Hermes)) { $Hermes = Join-Path $Root ".venvs\core\bin\hermes" }

if (-not $SkipDeps) {
    Step "core dependencies (Hermes + harness adapters)"
    & $Py -m pip install --quiet --upgrade pip wheel | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
    # hermes-agent pins Pillow==13.0.0 (3.14+) while browser-harness pins pillow==12.3.0;
    # that conflict is resolved only through the [tool.uv] overrides in its pyproject, so
    # plain pip cannot install it on Python 3.14. Use uv with the Pillow override.
    $OverrideFile = Join-Path ([System.IO.Path]::GetTempPath()) "hermes-pillow-override.txt"
    Set-Content -Path $OverrideFile -Value "Pillow==13.0.0" -Encoding utf8
    $Uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($Uv) {
        & $Uv.Source pip install --quiet --python $Py -e "$HermesSrc[web]" --override $OverrideFile
    } else {
        & $Py -m pip install --quiet -e "$HermesSrc[web]"
    }
    if ($LASTEXITCODE -ne 0) { throw "installing Hermes failed" }
    & $Py -m pip install --quiet fastapi uvicorn httpx websockets pyyaml python-dotenv tenacity apscheduler `
        sqlglot dateparser icalendar GitPython apprise textual prometheus-client casbin trafilatura `
        pyperclip mss a2a-sdk opentelemetry-api opentelemetry-sdk sentry-sdk "mcp==2.3.0" pytest pytest-asyncio
    if ($LASTEXITCODE -ne 0) { throw "installing harness adapter dependencies failed" }
    Write-Host "  installed into .venvs\core"

    if ($WithHeavy) {
        Step "sidecar dependencies (ml-perception, orchestration, evals)"
        $sidecarPackages = @{
            "ml-perception" = @("pillow", "pytesseract", "opencv-python-headless", "sqlite-vec")
            "orchestration" = @("prefect", "celery", "redis")
            "evals" = @("deepeval", "evidently", "ragas")
        }
        foreach ($name in $sidecarPackages.Keys) {
            $sidecar = Join-Path $Root ".venvs\$name\Scripts\python.exe"
            & $sidecar -m pip install --quiet --upgrade pip wheel | Out-Null
            $packages = $sidecarPackages[$name]
            & $sidecar -m pip install --quiet $packages
            if ($LASTEXITCODE -ne 0) { throw "installing sidecar dependencies failed for $name" }
            Write-Host "  installed into .venvs\$name"
        }
    } else {
        Write-Host "  sidecar venvs left empty (adapters report ready-needs-config; rerun with -WithHeavy)"
    }
} else {
    Write-Host "  -SkipDeps: not installing python packages"
}

Step "workspace HERMES_HOME"
New-Item -ItemType Directory -Force -Path $env:HERMES_HOME | Out-Null
$ConfigPath = Join-Path $env:HERMES_HOME "config.yaml"
if (-not (Test-Path $ConfigPath)) {
    & $Hermes doctor 2>&1 | Out-Null
}
if (-not (Test-Path $ConfigPath)) {
    Set-Content -Path $ConfigPath -Value "plugins:`n  enabled: []`n  disabled: []`n" -Encoding utf8
    Write-Host "  wrote a minimal config.yaml"
}
Write-Host "  $env:HERMES_HOME"

Step "workspace skills"
$skillRoot = Join-Path $env:HERMES_HOME "skills\harness"
New-Item -ItemType Directory -Force -Path $skillRoot | Out-Null
Get-ChildItem (Join-Path $Root "harness\skills") -Directory | ForEach-Object {
    $source = Join-Path $_.FullName "SKILL.md"
    if (-not (Test-Path $source)) { return }
    $target = Join-Path $skillRoot $_.Name
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Copy-Item $source (Join-Path $target "SKILL.md") -Force
    Write-Host "  installed skill $($_.Name)"
}

Step "hermes runtime venv (MCP SDK used by ``hermes mcp test``)"
& $Hermes doctor 2>&1 | Out-Null
$runtimePythons = Get-ChildItem (Join-Path $env:HERMES_HOME "installs") -Recurse -Filter "python.exe" -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match "\\environments\\[^\\]+\\venv\\Scripts\\python\.exe$" }
foreach ($runtimePy in $runtimePythons) {
    & $runtimePy.FullName -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('mcp') else 1)"
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  $($runtimePy.Directory.Parent.Parent.Parent.Name): mcp already present"
        continue
    }
    Write-Host "  installing mcp==2.3.0 into $($runtimePy.FullName)"
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        & $uv.Source pip install --quiet --python $runtimePy.FullName "mcp==2.3.0"
    } else {
        & $runtimePy.FullName -m pip install --quiet "mcp==2.3.0"
    }
    if ($LASTEXITCODE -ne 0) { throw "installing mcp into the Hermes runtime venv failed" }
}

Step "registering harness MCP server"
& $Py (Join-Path $Root "scripts\register_mcp.py") --workspace $Root
if ($LASTEXITCODE -ne 0) { throw "MCP registration failed" }

if ($Verify) {
    Step "verification gates"
    & $Py (Join-Path $Root "scripts\verify_registry.py")
    & $Py (Join-Path $Root "scripts\verify_ui.py")
}

Write-Host @"

bootstrap complete.
  next: .\scripts\dev.ps1        # 9219 dashboard, 9220 harness UI, 9221 gateway
  gates: .\.venvs\core\Scripts\python.exe scripts\verify_ui.py
         .\.venvs\core\Scripts\python.exe scripts\verify_registry.py --self-test
"@
