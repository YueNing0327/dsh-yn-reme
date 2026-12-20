# Roll back install-0.2.ps1 using the backup it made.
param(
  [Parameter(Mandatory = $true)][string]$Stamp,
  [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop')
)
$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent $PSScriptRoot
$backup = Join-Path $source "backup\$Stamp"
if (-not (Test-Path -LiteralPath (Join-Path $backup 'MANIFEST.txt'))) { throw "No backup at $backup" }
$panelDir = Join-Path $ProfileDir 'node_modules\@local\dsh-memory-panel'
$pluginDir = Join-Path $ProfileDir 'local-plugins\reme-panel-spaces-0.2.0'
Copy-Item -LiteralPath (Join-Path $backup 'cordis.patch.yml') -Destination (Join-Path $ProfileDir 'cordis.patch.yml') -Force
Copy-Item -LiteralPath (Join-Path $backup 'package.json') -Destination (Join-Path $ProfileDir 'package.json') -Force
Remove-Item -LiteralPath $panelDir -Recurse -Force
Copy-Item -LiteralPath (Join-Path $backup 'dsh-memory-panel') -Destination $panelDir -Recurse
if (Test-Path -LiteralPath (Join-Path $backup 'reme-panel-spaces-0.2.0')) {
  Remove-Item -LiteralPath $pluginDir -Recurse -Force
  Copy-Item -LiteralPath (Join-Path $backup 'reme-panel-spaces-0.2.0') -Destination $pluginDir -Recurse
} elseif (Test-Path -LiteralPath $pluginDir) {
  Remove-Item -LiteralPath $pluginDir -Recurse -Force
}
Write-Output "Rolled back to backup $Stamp. Restart the DSH desktop app."
