# One-click rollback for @local/dsh-memory-panel 0.3.0 install.ps1.
# Restores cordis.patch.yml, package.json, @local/dsh-memory-panel, and legacy reme-panel-spaces-0.2.0.
param(
  [string]$Stamp,
  [switch]$Latest,
  [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop')
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$backupRoot = Join-Path $root 'backup'

if ($Latest -and -not $Stamp) {
  if (-not (Test-Path -LiteralPath $backupRoot)) { throw "No backup directory found at $backupRoot" }
  $latestDir = Get-ChildItem -LiteralPath $backupRoot -Directory | Sort-Object Name -Descending | Select-Object -First 1
  if (-not $latestDir) { throw "No backups found in $backupRoot" }
  $Stamp = $latestDir.Name
}

if (-not $Stamp) {
  throw 'Specify -Stamp <yyyyMMdd-HHmmss> or -Latest'
}

$backup = Join-Path $backupRoot $Stamp
$manifestFile = Join-Path $backup 'MANIFEST.txt'
if (-not (Test-Path -LiteralPath $manifestFile)) { throw "Invalid backup (missing MANIFEST.txt): $backup" }

$panelDir = Join-Path $ProfileDir 'node_modules\@local\dsh-memory-panel'
$legacyPluginDir = Join-Path $ProfileDir 'local-plugins\reme-panel-spaces-0.2.0'

Copy-Item -LiteralPath (Join-Path $backup 'cordis.patch.yml') -Destination (Join-Path $ProfileDir 'cordis.patch.yml') -Force
Copy-Item -LiteralPath (Join-Path $backup 'package.json') -Destination (Join-Path $ProfileDir 'package.json') -Force

if (Test-Path -LiteralPath $panelDir) {
  Remove-Item -LiteralPath $panelDir -Recurse -Force
}
if (Test-Path -LiteralPath (Join-Path $backup 'dsh-memory-panel')) {
  Copy-Item -LiteralPath (Join-Path $backup 'dsh-memory-panel') -Destination $panelDir -Recurse
}

if (Test-Path -LiteralPath (Join-Path $backup 'reme-panel-spaces-0.2.0')) {
  if (Test-Path -LiteralPath $legacyPluginDir) {
    Remove-Item -LiteralPath $legacyPluginDir -Recurse -Force
  }
  Copy-Item -LiteralPath (Join-Path $backup 'reme-panel-spaces-0.2.0') -Destination $legacyPluginDir -Recurse
} elseif (Test-Path -LiteralPath $legacyPluginDir) {
  Remove-Item -LiteralPath $legacyPluginDir -Recurse -Force
}

Write-Output "Rolled back cleanly to backup $Stamp."
Write-Output 'Restart the DSH desktop app to restore the previous state.'
