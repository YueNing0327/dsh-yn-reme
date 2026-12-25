<#
.SYNOPSIS
  Zero-manual-setup bootstrap for Steno v3 (@yuening0327/dsh-steno-plugin) on Windows.

.DESCRIPTION
  Deterministic first-run initialization designed for clean Windows / Windows Sandbox hosts:
    1. Detects Python >= 3.11 and creates an isolated virtualenv under <WorkspaceDir>\.venv.
    2. Installs the Steno Python backend from the local repository checkout (or GitHub repo URL).
    3. Prepares the 0.6B v2 local embedding model cache path (default: Qwen/Qwen3-Embedding-0.6B,
       configurable via -EmbeddingModel / -ModelCacheDir / HF_ENDPOINT).
    4. Creates initial workspace directories & templates (daily/, digest/, hot/rules.json,
       hot/persona.json, and .env template with REME_STENO_V3=1 default) in UTF-8 without BOM.
    5. Optionally installs the unified DSH plugin into <ProfileDir> and starts the backend
       service with REME_STENO_V3=1 (instant rollback via -StenoV3 0 or REME_STENO_V3=0).

  Zero hardcoded host paths. Zero manual dev environment variables required.
#>
[CmdletBinding()]
param(
    [string]$WorkspaceDir = $(if ($env:STENO_WORKSPACE_DIR) { $env:STENO_WORKSPACE_DIR } else { Join-Path $env:USERPROFILE '.steno' }),
    [string]$ProfileDir = $(if ($env:DSH_PROFILE_DIR) { $env:DSH_PROFILE_DIR } else { Join-Path $env:USERPROFILE '.dsh\profiles\desktop' }),
    [string]$ModelCacheDir = $(if ($env:STENO_MODEL_CACHE_DIR) { $env:STENO_MODEL_CACHE_DIR } else { Join-Path $env:USERPROFILE '.cache\steno\models' }),
    [string]$EmbeddingModel = $(if ($env:STENO_EMBEDDING_MODEL) { $env:STENO_EMBEDDING_MODEL } else { 'Qwen/Qwen3-Embedding-0.6B' }),
    [string]$RepoUrl = 'https://github.com/YueNing0327/dsh-yn-steno.git',
    [string]$PythonExe = '',
    [string]$PipIndexUrl = $(if ($env:PIP_INDEX_URL) { $env:PIP_INDEX_URL } else { '' }),
    [string]$HfEndpoint = $(if ($env:HF_ENDPOINT) { $env:HF_ENDPOINT } elseif ($env:HF_MIRROR_URL) { $env:HF_MIRROR_URL } else { '' }),
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 3457,
    [ValidateSet('0', '1')]
    [string]$StenoV3 = $(if ($env:REME_STENO_V3) { $env:REME_STENO_V3 } else { '1' }),
    [string]$Extras = 'twinwake',
    [switch]$SkipPythonInstall,
    [switch]$SkipModelDownload,
    [switch]$SkipStart,
    [switch]$InstallPlugin,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DshPkgDir = Split-Path -Parent $ScriptDir
$CandidateRepoRoot = Split-Path -Parent (Split-Path -Parent $DshPkgDir)
$HasLocalRepo = (Test-Path -LiteralPath (Join-Path $CandidateRepoRoot 'pyproject.toml')) -and (Test-Path -LiteralPath (Join-Path $CandidateRepoRoot 'reme'))

$VenvDir = Join-Path $WorkspaceDir '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$VenvReme = Join-Path $VenvDir 'Scripts\reme.exe'
$HotDir = Join-Path $WorkspaceDir 'hot'
$EnvFile = Join-Path $WorkspaceDir '.env'
$LogFile = Join-Path $WorkspaceDir 'steno-service.log'
$Endpoint = "http://${BindHost}:${Port}"

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Find-Python311Plus([string]$Explicit) {
    $candidates = @()
    if ($Explicit) { $candidates += $Explicit }
    foreach ($cmd in @('python', 'python3', 'py')) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) { $candidates += $found.Source }
    }
    foreach ($cand in ($candidates | Select-Object -Unique)) {
        try {
            $args = if ((Split-Path -Leaf $cand).ToLower() -eq 'py.exe') { @('-3', '-c', 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}|{sys.executable}")') } else { @('-c', 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}|{sys.executable}")') }
            $out = & $cand @args 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $parts = ($out | Select-Object -Last 1).Trim().Split('|')
                if ($parts.Length -eq 2) {
                    $ver = [version]$parts[0]
                    if ($ver -ge [version]'3.11') {
                        return $parts[1]
                    }
                }
            }
        } catch {
            continue
        }
    }
    return ''
}

Write-Host '[steno-bootstrap] Configuration:'
Write-Host "  WorkspaceDir   : $WorkspaceDir"
Write-Host "  ProfileDir     : $ProfileDir"
Write-Host "  ModelCacheDir  : $ModelCacheDir"
Write-Host "  EmbeddingModel : $EmbeddingModel"
Write-Host "  Endpoint       : $Endpoint"
Write-Host "  REME_STENO_V3  : $StenoV3"
Write-Host "  SourceMode     : $(if ($HasLocalRepo) { "local checkout ($CandidateRepoRoot)" } else { "git ($RepoUrl)" })"

if ($DryRun) {
    Write-Host '[DRY-RUN] Step 1: Detect Python >= 3.11 and create venv at' $VenvDir
    Write-Host '[DRY-RUN] Step 2: Install Steno backend dependencies'
    Write-Host '[DRY-RUN] Step 3: Prepare 0.6B v2 embedding model cache at' $ModelCacheDir
    Write-Host '[DRY-RUN] Step 4: Initialize workspace templates (daily/, digest/, hot/rules.json, hot/persona.json, .env)'
    if ($InstallPlugin) {
        Write-Host '[DRY-RUN] Step 5a: Register @yuening0327/dsh-steno-plugin into' $ProfileDir
    }
    if (-not $SkipStart) {
        Write-Host "[DRY-RUN] Step 5b: Start Steno backend at $Endpoint with REME_STENO_V3=$StenoV3"
    }
    exit 0
}

# Step 1: Workspace directories & initial templates (UTF-8 no BOM)
foreach ($dir in @($WorkspaceDir, (Join-Path $WorkspaceDir 'daily'), (Join-Path $WorkspaceDir 'digest'), $HotDir, $ModelCacheDir)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
foreach ($tpl in @('rules.json', 'persona.json')) {
    $tplPath = Join-Path $HotDir $tpl
    if (-not (Test-Path -LiteralPath $tplPath)) {
        Write-Utf8NoBom $tplPath "[]`n"
        Write-Host "[steno-bootstrap] Created template: $tplPath"
    }
}
if (-not (Test-Path -LiteralPath $EnvFile)) {
    $cacheSlash = $ModelCacheDir.Replace('\', '/')
    $envTemplate = @(
        '# Steno v3 Workspace Configuration (auto-generated by bootstrap.ps1)',
        '# Set REME_STENO_V3=0 to roll back immediately to the legacy search path.',
        "REME_STENO_V3=$StenoV3",
        "REME_HOST=$BindHost",
        "REME_PORT=$Port",
        "STENO_MODEL_CACHE_DIR=$cacheSlash",
        "HF_HOME=$cacheSlash",
        "EMBEDDING_MODEL_NAME=$EmbeddingModel",
        'EMBEDDING_API_KEY=EMPTY',
        'LLM_API_KEY=',
        'LLM_BASE_URL=https://api.deepseek.com/v1',
        'LLM_MODEL_NAME=deepseek-chat',
        '# Optional instance token (leave empty for local-only mode):',
        '# REME_API_TOKEN='
    ) -join "`n"
    Write-Utf8NoBom $EnvFile ($envTemplate + "`n")
    Write-Host "[steno-bootstrap] Created workspace .env template: $EnvFile"
} else {
    Write-Host "[steno-bootstrap] Preserving existing .env: $EnvFile"
}

# Step 2: Python venv & Steno backend install
if (-not $SkipPythonInstall) {
    $basePython = Find-Python311Plus $PythonExe
    if (-not $basePython) {
        throw 'Python >= 3.11 was not found on PATH. Install Python 3.11+ or pass -PythonExe <path>.'
    }
    Write-Host "[steno-bootstrap] Using Python: $basePython"
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Write-Host "[steno-bootstrap] Creating virtual environment at $VenvDir ..."
        & $basePython -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw 'Failed to create Python virtual environment.' }
    }
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input')
    if ($PipIndexUrl) { $pipArgs += @('--index-url', $PipIndexUrl) }
    $installTarget = if ($HasLocalRepo) {
        if ($Extras) { "${CandidateRepoRoot}[${Extras}]" } else { $CandidateRepoRoot }
    } else {
        if ($Extras) { "git+${RepoUrl}#egg=reme-ai[${Extras}]" } else { "git+${RepoUrl}" }
    }
    if ($HasLocalRepo) {
        $pipArgs += @('-e', $installTarget)
    } else {
        $pipArgs += @($installTarget)
    }
    Write-Host "[steno-bootstrap] Installing Steno backend: $installTarget"
    & $VenvPython @pipArgs
    if ($LASTEXITCODE -ne 0) { throw "pip install failed for $installTarget" }
}

# Step 3: 0.6B v2 embedding model download / cache verification
if (-not $SkipModelDownload -and (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "[steno-bootstrap] Preparing 0.6B v2 embedding model ($EmbeddingModel) in $ModelCacheDir ..."
    $env:HF_HOME = $ModelCacheDir
    $env:STENO_MODEL_CACHE_DIR = $ModelCacheDir
    if ($HfEndpoint) { $env:HF_ENDPOINT = $HfEndpoint }
    $dlScript = @'
import os, sys
model_id = sys.argv[1]
cache_dir = sys.argv[2]
os.makedirs(cache_dir, exist_ok=True)
try:
    from huggingface_hub import snapshot_download
    path = snapshot_download(repo_id=model_id, cache_dir=cache_dir)
    print(f"[steno-bootstrap] Embedding model cached at: {path}")
except ImportError:
    print("[steno-bootstrap] huggingface_hub not installed; skipping automatic download. Install huggingface_hub or configure EMBEDDING_BASE_URL for remote/Ollama embeddings.")
except Exception as exc:
    print(f"[steno-bootstrap] Model download skipped ({exc}); you can retry later or set HF_ENDPOINT / EMBEDDING_BASE_URL.")
'@
    & $VenvPython -c $dlScript $EmbeddingModel $ModelCacheDir
}

# Step 4: Optional DSH plugin registration
if ($InstallPlugin) {
    $pluginInstallScript = Join-Path $DshPkgDir 'plugins\dsh-steno-plugin\scripts\install.ps1'
    if (Test-Path -LiteralPath $pluginInstallScript) {
        & $pluginInstallScript -ProfileDir $ProfileDir -Endpoint $Endpoint -HotDir $HotDir
    } else {
        Write-Warning "Plugin install script not found at $pluginInstallScript; install via: dsh plugin add `"$DshPkgDir`""
    }
}

# Step 5: Start backend service with REME_STENO_V3 default
if (-not $SkipStart) {
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        throw "Virtualenv Python not found at $VenvPython. Run without -SkipPythonInstall first."
    }
    $env:REME_STENO_V3 = $StenoV3
    $env:STENO_MODEL_CACHE_DIR = $ModelCacheDir
    $env:HF_HOME = $ModelCacheDir
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:NO_PROXY = 'localhost,127.0.0.1,::1'

    $startArgs = @(
        'start',
        "workspace_dir=$WorkspaceDir",
        "service.host=$BindHost",
        "service.port=$Port",
        'enable_logo=false',
        'jobs.dream_cron.enabled=false'
    )
    Write-Host "[steno-bootstrap] Starting Steno backend at $Endpoint (REME_STENO_V3=$StenoV3) ..."
    if (Test-Path -LiteralPath $VenvReme) {
        Start-Process -FilePath $VenvReme -ArgumentList $startArgs -WorkingDirectory $WorkspaceDir -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + '.err') -WindowStyle Hidden | Out-Null
    } else {
        $pyArgs = @('-c', "import sys; sys.argv=['reme'] + sys.argv[1:]; from reme.reme import main; sys.exit(main())") + $startArgs
        Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $WorkspaceDir -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + '.err') -WindowStyle Hidden | Out-Null
    }

    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            $resp = Invoke-WebRequest -Uri "$Endpoint/health_check" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300) {
                $healthy = $true
                break
            }
        } catch {
            continue
        }
    }
    if ($healthy) {
        Write-Host "[steno-bootstrap] Steno backend is healthy at $Endpoint (REME_STENO_V3=$StenoV3)."
    } else {
        Write-Warning "Steno backend did not respond to $Endpoint/health_check within 30s. Inspect $LogFile and $LogFile.err."
    }
}

Write-Host '[steno-bootstrap] Done.'
