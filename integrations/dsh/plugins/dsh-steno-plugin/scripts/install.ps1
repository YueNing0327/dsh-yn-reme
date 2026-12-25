[CmdletBinding()]
param(
    [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop'),
    [string]$Endpoint = 'http://127.0.0.1:3457',
    [string]$HotDir = '',
    [string]$EvidenceDir = '',
    [string]$TokenFile = '',
    [int]$MaxQueries = 8,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PackageSrc = Join-Path (Split-Path -Parent $ScriptRoot) 'package'
$PluginId = 'dsh-steno-plugin-v3'
$TargetDir = Join-Path $ProfileDir "local-plugins\$PluginId"
$PatchFile = Join-Path $ProfileDir 'cordis.patch.yml'
$BackupDir = Join-Path $ProfileDir "backups\$PluginId"

$MarkerStart = '# >>> dsh-steno-plugin-v3'
$MarkerEnd = '# <<< dsh-steno-plugin-v3'

function ConvertTo-YamlScalar([string]$Value) {
    $escaped = $Value.Replace('\', '/').Replace('"', '\"')
    return '"' + $escaped + '"'
}

$configLines = @(
    "        endpoint: $(ConvertTo-YamlScalar $Endpoint)",
    "        maxQueries: $MaxQueries"
)
if ($HotDir) {
    $configLines += "        hotDir: $(ConvertTo-YamlScalar $HotDir)"
}
if ($EvidenceDir) {
    $configLines += "        evidenceDir: $(ConvertTo-YamlScalar $EvidenceDir)"
}
if ($TokenFile) {
    $configLines += "        tokenFile: $(ConvertTo-YamlScalar $TokenFile)"
}

$patchBlock = @(
    $MarkerStart,
    '- insert:',
    "    - id: $PluginId",
    "      name: ./local-plugins/$PluginId/index.mjs",
    '      config:'
) + $configLines + @(
    $MarkerEnd
) -join "`n"

if (-not (Test-Path $PackageSrc)) {
    throw "Package source directory not found: $PackageSrc"
}

Write-Host "[install] PackageSrc : $PackageSrc"
Write-Host "[install] TargetDir  : $TargetDir"
Write-Host "[install] PatchFile  : $PatchFile"
Write-Host "[install] Endpoint   : $Endpoint"
Write-Host "[install] HotDir     : $(if ($HotDir) { $HotDir } else { '(unset - quiet disable)' })"

if ($DryRun) {
    Write-Host "[DRY-RUN] Would copy package files to $TargetDir"
    Write-Host "[DRY-RUN] Would back up $PatchFile into $BackupDir"
    Write-Host "[DRY-RUN] Would append/update cordis.patch.yml block:"
    Write-Host $patchBlock
    exit 0
}

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
if (-not (Test-Path $ProfileDir)) {
    New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null
    Write-Host "[install] Created initial DSH profile directory: $ProfileDir"
}
if (-not (Test-Path $PatchFile)) {
    [System.IO.File]::WriteAllText($PatchFile, "# Auto-initialized by Steno v3 installer`n", $utf8NoBom)
    Write-Host "[install] Created initial cordis.patch.yml: $PatchFile"
}

# 1. Backup cordis.patch.yml (UTF-8 no BOM preserved)
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupPath = Join-Path $BackupDir "cordis.patch.yml.$stamp.bak"
Copy-Item -Path $PatchFile -Destination $backupPath -Force
Write-Host "[install] Backup created: $backupPath"

# 2. Deploy package files
if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
}
Copy-Item -Path $PackageSrc -Destination $TargetDir -Recurse -Force
Write-Host "[install] Deployed package to: $TargetDir"

# 3. Update cordis.patch.yml with UTF-8 (zero BOM)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$existing = [System.IO.File]::ReadAllText($PatchFile, $utf8NoBom)
$pattern = "(?s)$([regex]::Escape($MarkerStart)).*?$([regex]::Escape($MarkerEnd))"

if ([regex]::IsMatch($existing, $pattern)) {
    $updated = [regex]::Replace($existing, $pattern, $patchBlock)
} else {
    $sep = if ($existing.EndsWith("`n")) { "`n" } else { "`n`n" }
    $updated = $existing + $sep + $patchBlock + "`n"
}

[System.IO.File]::WriteAllText($PatchFile, $updated, $utf8NoBom)
Write-Host "[install] Updated $PatchFile (UTF-8 without BOM)."
Write-Host "[install] Done. Restart or reload DSH to activate steno_search / steno_hot."
