[CmdletBinding()]
param(
    [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop'),
    [switch]$RestoreLatestBackup,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$PluginId = 'dsh-steno-plugin-v3'
$TargetDir = Join-Path $ProfileDir "local-plugins\$PluginId"
$PatchFile = Join-Path $ProfileDir 'cordis.patch.yml'
$BackupDir = Join-Path $ProfileDir "backups\$PluginId"

$MarkerStart = '# >>> dsh-steno-plugin-v3'
$MarkerEnd = '# <<< dsh-steno-plugin-v3'

Write-Host "[rollback] TargetDir : $TargetDir"
Write-Host "[rollback] PatchFile : $PatchFile"

if ($DryRun) {
    if ($RestoreLatestBackup) {
        Write-Host "[DRY-RUN] Would restore latest backup from $BackupDir to $PatchFile"
    } else {
        Write-Host "[DRY-RUN] Would remove marker block ($MarkerStart .. $MarkerEnd) from $PatchFile"
    }
    Write-Host "[DRY-RUN] Would remove directory $TargetDir if present"
    exit 0
}

if ($RestoreLatestBackup) {
    if (-not (Test-Path $BackupDir)) {
        throw "Backup directory not found: $BackupDir"
    }
    $latest = Get-ChildItem -Path $BackupDir -Filter 'cordis.patch.yml.*.bak' |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if (-not $latest) {
        throw "No backup files found in $BackupDir"
    }
    Copy-Item -Path $latest.FullName -Destination $PatchFile -Force
    Write-Host "[rollback] Restored backup: $($latest.FullName)"
} elseif (Test-Path $PatchFile) {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $existing = [System.IO.File]::ReadAllText($PatchFile, $utf8NoBom)
    $pattern = "(?s)\r?\n?$([regex]::Escape($MarkerStart)).*?$([regex]::Escape($MarkerEnd))\r?\n?"
    if ([regex]::IsMatch($existing, $pattern)) {
        $updated = [regex]::Replace($existing, $pattern, "`n")
        [System.IO.File]::WriteAllText($PatchFile, $updated, $utf8NoBom)
        Write-Host "[rollback] Removed $PluginId block from $PatchFile (UTF-8 without BOM)."
    } else {
        Write-Host "[rollback] Marker block not present in $PatchFile; no change needed."
    }
}

if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
    Write-Host "[rollback] Removed $TargetDir"
} else {
    Write-Host "[rollback] Target directory already absent: $TargetDir"
}

Write-Host "[rollback] Done."
