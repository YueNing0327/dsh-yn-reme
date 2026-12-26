<#
.SYNOPSIS
  Zero-manual-setup bootstrap for Steno v3 (@yuening0327/dsh-steno-plugin) on Windows.

.DESCRIPTION
  Deterministic first-run initialization designed for clean Windows / Windows Sandbox hosts:
    1. Detects Python >= 3.11 and creates an isolated virtualenv under <WorkspaceDir>\.venv.
    2. Installs the Steno Python backend from the local repository checkout (or GitHub repo URL).
    3. Prepares the 0.6B v2 distilled local embedding model cache path
       (default: YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl,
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
    [string]$EmbeddingModel = $(if ($env:STENO_LOCAL_EMBEDDING_MODEL) { $env:STENO_LOCAL_EMBEDDING_MODEL } elseif ($env:STENO_EMBEDDING_MODEL) { $env:STENO_EMBEDDING_MODEL } else { 'YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl' }),
    [string]$RepoUrl = 'https://github.com/YueNing0327/dsh-yn-steno.git',
    [string]$PythonExe = '',
    [string]$PipIndexUrl = $(if ($env:PIP_INDEX_URL) { $env:PIP_INDEX_URL } else { '' }),
    [string]$HfEndpoint = $(if ($env:HF_ENDPOINT) { $env:HF_ENDPOINT } elseif ($env:HF_MIRROR_URL) { $env:HF_MIRROR_URL } else { '' }),
    [string]$BindHost = '127.0.0.1',
    [ValidateRange(0,65535)]
    [int]$Port = $(if ($env:STENO_PORT) { [int]$env:STENO_PORT } else { 0 }),
    [ValidateSet('0', '1')]
    [string]$StenoV3 = $(if ($env:REME_STENO_V3) { $env:REME_STENO_V3 } else { '1' }),
    [string]$Extras = 'twinwake',
    [switch]$SkipPythonInstall,
    [switch]$SkipLocalEmbeddingDeps,
    [switch]$SkipModelDownload,
    [switch]$SkipStart,
    [switch]$InstallPlugin,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DshPkgDir = Split-Path -Parent $ScriptDir
$VendorWheelDir = Join-Path $DshPkgDir 'vendor\wheels'
$BundledWheel = if (Test-Path -LiteralPath $VendorWheelDir) {
    Get-ChildItem -LiteralPath $VendorWheelDir -Filter 'reme_ai-*.whl' -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
} else {
    $null
}
$HasBundledWheel = ($null -ne $BundledWheel)
$CandidateRepoRoot = Split-Path -Parent (Split-Path -Parent $DshPkgDir)
$HasLocalRepo = (Test-Path -LiteralPath (Join-Path $CandidateRepoRoot 'pyproject.toml')) -and (Test-Path -LiteralPath (Join-Path $CandidateRepoRoot 'reme'))

$VenvDir = Join-Path $WorkspaceDir '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$VenvReme = Join-Path $VenvDir 'Scripts\reme.exe'
$HotDir = Join-Path $WorkspaceDir 'hot'
$EnvFile = Join-Path $WorkspaceDir '.env'
$LogFile = Join-Path $WorkspaceDir 'steno-service.log'
if ($Port -eq 0) {
    $Probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    try { $Probe.Start(); $Port = $Probe.LocalEndpoint.Port } finally { $Probe.Stop() }
}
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
    # 1. Prefer DeepSeek Harness bundled Python runtime (reused read-only to create an isolated plugin venv)
    $dshRoots = @()
    if ($env:DSH_INSTALL_DIR) { $dshRoots += $env:DSH_INSTALL_DIR }
    if ($env:LOCALAPPDATA) {
        $dshRoots += (Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness')
        $dshRoots += (Join-Path $env:LOCALAPPDATA 'Programs\dsh')
        $dshRoots += (Join-Path $env:LOCALAPPDATA 'dsh-runtimes\dsh-primary-runtime')
    }
    if ($env:ProgramFiles) {
        $dshRoots += (Join-Path $env:ProgramFiles 'DeepSeek Harness')
    }
    if ($env:USERPROFILE) {
        $dshRoots += (Join-Path $env:USERPROFILE '.dsh\dsh-runtimes\dsh-primary-runtime')
        $dshRoots += (Join-Path $env:USERPROFILE 'dsh-runtimes\dsh-primary-runtime')
    }
    foreach ($root in ($dshRoots | Select-Object -Unique)) {
        if (-not $root) { continue }
        foreach ($rel in @(
            'resources\runtime\primary-runtime\dependencies\python\python.exe',
            'dependencies\python\python.exe',
            'python\python.exe'
        )) {
            $p = Join-Path $root $rel
            if (Test-Path -LiteralPath $p) { $candidates += $p }
        }
    }
    # 2. Fallback to system PATH Python
    foreach ($cmd in @('python', 'python3', 'py')) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) { $candidates += $found.Source }
    }
    foreach ($cand in ($candidates | Select-Object -Unique)) {
        try {
            $probeCode = 'import sys; print(str(sys.version_info[0])+chr(46)+str(sys.version_info[1])+chr(124)+sys.executable)'
            $pyProbeArgs = if ((Split-Path -Leaf $cand).ToLower() -eq 'py.exe') { @('-3', '-c', $probeCode) } else { @('-c', $probeCode) }
            $out = & $cand @pyProbeArgs 2>$null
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
Write-Host "  SourceMode     : $(if ($HasBundledWheel) { "bundled wheel ($($BundledWheel.Name))" } elseif ($HasLocalRepo) { "local checkout ($CandidateRepoRoot)" } else { "git ($RepoUrl)" })"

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
        "STENO_LOCAL_EMBEDDING_MODEL=$EmbeddingModel",
        'STENO_EMBEDDING_ENABLED=1',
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
    $refreshBundle = $HasBundledWheel -and (Test-Path -LiteralPath $VenvReme)
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input')
    if ($PipIndexUrl) { $pipArgs += @('--index-url', $PipIndexUrl) }
    $installTarget = if ($HasBundledWheel) {
        if ($Extras) { "$($BundledWheel.FullName)[${Extras}]" } else { $BundledWheel.FullName }
    } elseif ($HasLocalRepo) {
        if ($Extras) { "${CandidateRepoRoot}[${Extras}]" } else { $CandidateRepoRoot }
    } else {
        if ($Extras) { "git+${RepoUrl}#egg=reme-ai[${Extras}]" } else { "git+${RepoUrl}" }
    }
    if ($HasBundledWheel) {
        $pipArgs += @($installTarget)
    } elseif ($HasLocalRepo) {
        $pipArgs += @('-e', $installTarget)
    } else {
        $pipArgs += @($installTarget)
    }
    Write-Host "[steno-bootstrap] Installing Steno backend: $installTarget"
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $VenvPython @pipArgs
    $pipExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($pipExit -ne 0) { throw "pip install failed for $installTarget" }
    # Plugin revisions can bundle different code under the same upstream wheel version.
    if ($refreshBundle) {
        & $VenvPython -m pip install --disable-pip-version-check --no-input --no-index --no-deps --force-reinstall $BundledWheel.FullName
        if ($LASTEXITCODE -ne 0) { throw 'Failed to refresh the bundled Steno backend' }
    }

    # Optional lightweight CPU torch + transformers for default local_hf embedding (graceful BM25 fallback if skipped/failed)
    if (-not $SkipLocalEmbeddingDeps) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & $VenvPython -c "import torch, transformers" 2>$null
        $hasLocalEmbDeps = ($LASTEXITCODE -eq 0)
        if (-not $hasLocalEmbDeps) {
            Write-Host '[steno-bootstrap] Installing lightweight CPU torch + transformers + msvc-runtime for local 0.6B v2 embeddings...'
            $torchArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', 'torch')
            if ($PipIndexUrl) {
                $torchArgs += @('--index-url', $PipIndexUrl)
            } else {
                $torchArgs += @('--index-url', 'https://download.pytorch.org/whl/cpu')
            }
            & $VenvPython @torchArgs
            $torchExit = $LASTEXITCODE
            $tfArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', 'transformers', 'huggingface_hub', 'msvc-runtime')
            if ($PipIndexUrl) { $tfArgs += @('--index-url', $PipIndexUrl) }
            & $VenvPython @tfArgs
            $tfExit = $LASTEXITCODE
            # Copy msvc-runtime DLLs into torch\lib so PyTorch loads cleanly on fresh Windows hosts without system VC++ Redistributable
            $sitePkgDir = Join-Path $VenvDir 'Lib\site-packages'
            $torchLibDir = Join-Path $sitePkgDir 'torch\lib'
            if (Test-Path -LiteralPath $torchLibDir) {
                foreach ($dllSrcDir in @($sitePkgDir, (Join-Path $VenvDir 'Scripts'), (Join-Path $VenvDir 'DLLs'))) {
                    if (-not (Test-Path -LiteralPath $dllSrcDir)) { continue }
                    Get-ChildItem -LiteralPath $dllSrcDir -Filter '*.dll' -ErrorAction SilentlyContinue | Where-Object {
                        $_.Name -match '^(msvcp|vcruntime|concrt|vcomp|ucrtbase)'
                    } | ForEach-Object {
                        $destDll = Join-Path $torchLibDir $_.Name
                        if (-not (Test-Path -LiteralPath $destDll)) {
                            Copy-Item -LiteralPath $_.FullName -Destination $destDll -ErrorAction SilentlyContinue
                        }
                    }
                }
            }
            & $VenvPython -c "import torch, transformers; print('[steno-bootstrap] Verified local_hf runtime: torch=' + torch.__version__ + ' transformers=' + transformers.__version__)"
            $verifyExit = $LASTEXITCODE
            if ($torchExit -ne 0 -or $tfExit -ne 0 -or $verifyExit -ne 0) {
                Write-Warning 'Optional local embedding deps (torch/transformers) could not be verified; Steno will gracefully run in BM25-only mode.'
            }
        }
        $ErrorActionPreference = $prevEap
    }
}

# Step 3: 0.6B v2 embedding model download / cache verification
if (-not $SkipModelDownload -and (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "[steno-bootstrap] Preparing 0.6B v2 embedding model ($EmbeddingModel) in $ModelCacheDir ..."
    $env:HF_HOME = $ModelCacheDir
    $env:STENO_MODEL_CACHE_DIR = $ModelCacheDir
    if ($HfEndpoint) { $env:HF_ENDPOINT = $HfEndpoint }
    # Ensure huggingface_hub is available in the isolated plugin venv (zero stderr on missing module)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $VenvPython -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('huggingface_hub') else 1)"
    $hasHfHub = ($LASTEXITCODE -eq 0)
    if (-not $hasHfHub) {
        $hubArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', 'huggingface_hub')
        if ($PipIndexUrl) { $hubArgs += @('--index-url', $PipIndexUrl) }
        & $VenvPython @hubArgs
        if ($LASTEXITCODE -ne 0) {
            $ErrorActionPreference = $prevEap
            throw 'Failed to install huggingface_hub in isolated venv.'
        }
    }
    $ErrorActionPreference = $prevEap
    $dlScript = @'
import hashlib, os, pathlib, ssl, sys, urllib.request, zipfile

DEFAULT_MODEL_ID = "YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl"
DEFAULT_SUBDIR = "steno-qwen3-embedding-0.6b-v2-mrl"
DEFAULT_ARCHIVE_URL = (
    "https://github.com/YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl/"
    "releases/download/v2.0.0/steno-qwen3-embedding-0.6b-v2-mrl.zip"
)
EXPECTED_WEIGHTS_SHA256 = "3322a67a21d9d3b6e91b27367a149b8b49b0e4e876e33953dab4b4854a70bdac"

def build_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().lower()

def is_valid_local_dir(d: pathlib.Path, expected_sha: str = "") -> bool:
    cfg = d / "config.json"
    weights = d / "model.safetensors"
    if not (cfg.is_file() and weights.is_file()):
        return False
    if expected_sha:
        return sha256_file(weights) == expected_sha.lower()
    return True

model_id = sys.argv[1].strip()
cache_dir = pathlib.Path(sys.argv[2])
cache_dir.mkdir(parents=True, exist_ok=True)

# 1. If model_id is already a valid local directory, accept it directly
if pathlib.Path(model_id).is_dir() and is_valid_local_dir(pathlib.Path(model_id)):
    print(f"[steno-bootstrap] Using existing local model directory: {model_id}")
    sys.exit(0)

# 2. Public GitHub Release anonymous download for default distilled 0.6B v2 model
archive_url = os.environ.get("STENO_MODEL_ARCHIVE_URL", "").strip()
if model_id == DEFAULT_MODEL_ID or archive_url:
    target_dir = cache_dir / DEFAULT_SUBDIR
    expected_sha = EXPECTED_WEIGHTS_SHA256 if model_id == DEFAULT_MODEL_ID else ""
    if is_valid_local_dir(target_dir, expected_sha):
        print(f"[steno-bootstrap] Distilled 0.6B v2 model already cached & SHA-256 verified: {target_dir}")
        sys.exit(0)
    url = archive_url or DEFAULT_ARCHIVE_URL
    zip_path = cache_dir / (DEFAULT_SUBDIR + ".zip.part")
    print(f"[steno-bootstrap] Downloading distilled 0.6B v2 weights anonymously from {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "steno-bootstrap/3.3.0"})
    with urllib.request.urlopen(req, timeout=600, context=build_ssl_context()) as resp, zip_path.open("wb") as out:
        while True:
            buf = resp.read(1 << 20)
            if not buf:
                break
            out.write(buf)
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(target_dir)
    zip_path.unlink(missing_ok=True)
    actual_sha = sha256_file(target_dir / "model.safetensors")
    if expected_sha and actual_sha != expected_sha:
        print(f"[steno-bootstrap] ERROR: SHA-256 mismatch for model.safetensors: got {actual_sha}, expected {expected_sha}", file=sys.stderr)
        sys.exit(1)
    print(f"[steno-bootstrap] Distilled 0.6B v2 model cached & verified at: {target_dir} (sha256={actual_sha[:16]}...)")
    sys.exit(0)

# 3. Fallback: custom HuggingFace Hub model ID
from huggingface_hub import snapshot_download
endpoints = [os.environ.get("HF_ENDPOINT", "").strip()]
if "https://hf-mirror.com" not in endpoints:
    endpoints.append("https://hf-mirror.com")
last_err = None
for ep in endpoints:
    try:
        if ep:
            os.environ["HF_ENDPOINT"] = ep
        path = snapshot_download(repo_id=model_id, cache_dir=str(cache_dir))
        print(f"[steno-bootstrap] Embedding model cached at: {path} (endpoint={ep or 'default'})")
        sys.exit(0)
    except Exception as exc:
        last_err = exc
        print(f"[steno-bootstrap] Download attempt failed (endpoint={ep or 'default'}): {exc}")
print(f"[steno-bootstrap] ERROR: Model download failed after fallback: {last_err}", file=sys.stderr)
sys.exit(1)
'@
    $dlScriptPath = Join-Path $WorkspaceDir '_download_embedding_model.py'
    Write-Utf8NoBom $dlScriptPath $dlScript
    try {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & $VenvPython $dlScriptPath $EmbeddingModel $ModelCacheDir
        $dlExit = $LASTEXITCODE
        $ErrorActionPreference = $prevEap
        if ($dlExit -ne 0) { throw "Failed to download embedding model $EmbeddingModel." }
    } finally {
        Remove-Item -Force -ErrorAction SilentlyContinue $dlScriptPath
    }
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
    $env:STENO_LOCAL_EMBEDDING_MODEL = $EmbeddingModel
    $env:STENO_EMBEDDING_ENABLED = '1'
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
    $proc = if (Test-Path -LiteralPath $VenvReme) {
        Start-Process -FilePath $VenvReme -ArgumentList $startArgs -WorkingDirectory $WorkspaceDir -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + '.err') -WindowStyle Hidden -PassThru
    } else {
        $pyArgs = @('-c', "import sys; sys.argv=['reme'] + sys.argv[1:]; from reme.reme import main; sys.exit(main())") + $startArgs
        Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $WorkspaceDir -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + '.err') -WindowStyle Hidden -PassThru
    }
    if ($proc -and $proc.Id) {
        Write-Utf8NoBom (Join-Path $WorkspaceDir 'steno-service.pid') "$($proc.Id)`n"
    }

    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            $resp = Invoke-WebRequest -Uri "$Endpoint/health_check" -Method Post -ContentType 'application/json' -Body '{}' -UseBasicParsing -TimeoutSec 2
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
