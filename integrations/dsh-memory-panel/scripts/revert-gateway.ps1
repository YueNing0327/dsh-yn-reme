#Requires -Version 5
<#
  Restore the original gateway or a specific pre-patch backup.
#>
param(
  [string]$PluginDir = (Join-Path $env:USERPROFILE ".dsh\profiles\desktop\node_modules\@agentscope-ai\reme-dsh-plugin"),
  [string]$BackupPath = (Join-Path $PSScriptRoot "..\backup\status-gateway.js.orig")
)

$ErrorActionPreference = "Stop"
$target = Join-Path $PluginDir "dist\status-gateway.js"
if (-not (Test-Path -LiteralPath $BackupPath)) { throw "backup not found: $BackupPath" }
Copy-Item -LiteralPath $BackupPath -Destination $target -Force
Write-Output "restored: $target"
