# Install memory panel 0.2.0 into the DSH desktop profile (Windows PowerShell 5.1 compatible).
# Changes, all backed up first to <this project>\backup\<stamp>\ :
#   1. local-plugins\reme-panel-spaces-0.2.0\index.mjs      (new, read-only RPC gateway "remePanel")
#   2. cordis.patch.yml                                       (one insert block after reme-spaces)
#   3. node_modules\@local\dsh-memory-panel\                  (panel files replaced by this fork)
#   4. package.json                                           (dependency spec -> this fork)
# Rollback: scripts\rollback-0.2.ps1 -Stamp <stamp>
param(
  [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop')
)
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$source = Split-Path -Parent $PSScriptRoot
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $source "backup\$stamp"
$patchPath = Join-Path $ProfileDir 'cordis.patch.yml'
$manifestPath = Join-Path $ProfileDir 'package.json'
$panelDir = Join-Path $ProfileDir 'node_modules\@local\dsh-memory-panel'
$pluginDir = Join-Path $ProfileDir 'local-plugins\reme-panel-spaces-0.2.0'

foreach ($required in @($patchPath, $manifestPath, (Join-Path $panelDir 'lib\client.js'))) {
  if (-not (Test-Path -LiteralPath $required)) { throw "Missing $required" }
}
$node = 'F:\ai\node\node.exe'
& $node --check (Join-Path $source 'lib\client.js'); if ($LASTEXITCODE -ne 0) { throw 'client.js syntax check failed' }
& $node --check (Join-Path $source 'host\reme-panel-spaces.mjs'); if ($LASTEXITCODE -ne 0) { throw 'gateway syntax check failed' }

# 0. Backups
New-Item -ItemType Directory -Force -Path $backup | Out-Null
Copy-Item -LiteralPath $patchPath -Destination (Join-Path $backup 'cordis.patch.yml')
Copy-Item -LiteralPath $manifestPath -Destination (Join-Path $backup 'package.json')
Copy-Item -LiteralPath $panelDir -Destination (Join-Path $backup 'dsh-memory-panel') -Recurse
if (Test-Path -LiteralPath $pluginDir) { Copy-Item -LiteralPath $pluginDir -Destination (Join-Path $backup 'reme-panel-spaces-0.2.0') -Recurse }
[IO.File]::WriteAllText((Join-Path $backup 'MANIFEST.txt'), "profile=$ProfileDir`r`nstamp=$stamp`r`nplugin_existed=$(Test-Path -LiteralPath $pluginDir)`r`n", $utf8)

# 1. Gateway plugin
New-Item -ItemType Directory -Force -Path $pluginDir | Out-Null
Copy-Item -LiteralPath (Join-Path $source 'host\reme-panel-spaces.mjs') -Destination (Join-Path $pluginDir 'index.mjs') -Force

# 2. cordis.patch.yml insert (idempotent)
$patch = [IO.File]::ReadAllText($patchPath)
if ($patch -notmatch 'id:\s*reme-panel-spaces') {
  $anchor = "      name: ./local-plugins/reme-spaces-1.0.0-737f6963151b/index.mjs`r`n      config: {}"
  $eol = "`r`n"
  if (-not $patch.Contains($anchor)) { $anchor = $anchor.Replace("`r`n", "`n"); $eol = "`n" }
  if (-not $patch.Contains($anchor)) { throw 'reme-spaces insert block not found in cordis.patch.yml; not touching it' }
  $block = $anchor + $eol +
    "# reme-panel-spaces 0.2.0 (2026-12-20, Claude via Antigravity): read-only remePanel RPC for the sidebar memory panel." + $eol +
    "# Rollback: delete this insert block; code in local-plugins/reme-panel-spaces-0.2.0/; source: " + $source.Replace('\', '/') + $eol +
    "- insert:" + $eol +
    "    - id: reme-panel-spaces" + $eol +
    "      name: ./local-plugins/reme-panel-spaces-0.2.0/index.mjs" + $eol +
    "      config: {}"
  $index = $patch.IndexOf($anchor)
  $patch = $patch.Substring(0, $index) + $block + $patch.Substring($index + $anchor.Length)
  [IO.File]::WriteAllText($patchPath, $patch, $utf8)
}

# 3. Panel package files
foreach ($file in @('package.json', 'cordis.patch.yml', 'README.md', 'lib\index.js', 'lib\client.js')) {
  Copy-Item -LiteralPath (Join-Path $source $file) -Destination (Join-Path $panelDir $file) -Force
}

# 4. Dependency spec -> this fork (text replace keeps the rest of the manifest byte-identical)
$manifest = [IO.File]::ReadAllText($manifestPath)
$spec = 'file:' + $source.Replace('\', '/')
$updated = [regex]::Replace($manifest, '("@local/dsh-memory-panel"\s*:\s*")[^"]*(")', ('${1}' + $spec + '${2}'))
if ($updated -ne $manifest) { [IO.File]::WriteAllText($manifestPath, $updated, $utf8) }

Write-Output "Installed memory panel 0.2.0. Backup: $backup"
Write-Output 'Restart the DSH desktop app to load the new gateway plugin and panel.'
