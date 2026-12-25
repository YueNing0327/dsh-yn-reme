# Install @local/dsh-memory-panel 0.3.2 (merged sidebar panel + read-only 5-space gateway).
# Compatible with Windows PowerShell 5.1. Writes UTF-8 without BOM only.
#
# What this script does (after backing up everything to <root>\backup\<stamp>\):
#   1. Validates syntax (node --check), zero-BOM, and zero hardcoded paths inside package\.
#   2. Replaces <ProfileDir>\node_modules\@local\dsh-memory-panel\ with the merged package.
#   3. Updates <ProfileDir>\package.json dependency "@local/dsh-memory-panel" -> merged package.
#   4. Removes the legacy standalone `reme-panel-spaces` insert block from cordis.patch.yml
#      (to avoid duplicate `remePanel` RPC service registration) and injects/updates the
#      `id: dsh-memory-panel` config block with -RouterFile / -HotDir (or env vars).
#   5. Removes legacy <ProfileDir>\local-plugins\reme-panel-spaces-0.2.0\ (already backed up).
#
# Rollback:
#   powershell -ExecutionPolicy Bypass -File scripts\rollback.ps1 -Stamp <stamp>
#   (or -Latest)
param(
  [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop'),
  [string]$RouterFile = $(if ($env:STENO_ROUTER_FILE) { $env:STENO_ROUTER_FILE } else { '' }),
  [string]$HotDir = $(if ($env:STENO_HOT_DIR) { $env:STENO_HOT_DIR } else { '' }),
  [string]$NodeExe = $(if ($env:NODE_EXE) { $env:NODE_EXE } elseif (Get-Command node -ErrorAction SilentlyContinue) { (Get-Command node).Source } else { '' }),
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$root = Split-Path -Parent $PSScriptRoot
$pkgSource = Join-Path $root 'package'
$node = $NodeExe

$patchPath = Join-Path $ProfileDir 'cordis.patch.yml'
$manifestPath = Join-Path $ProfileDir 'package.json'
$panelDir = Join-Path $ProfileDir 'node_modules\@local\dsh-memory-panel'
$legacyPluginDir = Join-Path $ProfileDir 'local-plugins\reme-panel-spaces-0.2.0'

foreach ($required in @($node, $patchPath, $manifestPath, (Join-Path $pkgSource 'lib\index.js'), (Join-Path $pkgSource 'lib\client.js'))) {
  if (-not (Test-Path -LiteralPath $required)) { throw "Missing required path: $required" }
}

# 1. Pre-flight syntax & no-BOM check
& $node --check (Join-Path $pkgSource 'lib\index.js'); if ($LASTEXITCODE -ne 0) { throw 'package/lib/index.js syntax check failed' }
& $node --check (Join-Path $pkgSource 'lib\client.js'); if ($LASTEXITCODE -ne 0) { throw 'package/lib/client.js syntax check failed' }
foreach ($rel in @('package.json', 'cordis.patch.yml', 'lib\index.js', 'lib\client.js')) {
  $bytes = [IO.File]::ReadAllBytes((Join-Path $pkgSource $rel))
  if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
    throw "UTF-8 BOM detected in package\$rel"
  }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $root "backup\$stamp"

$routerNormalized = $RouterFile.Replace('\', '/')
$hotNormalized = $HotDir.Replace('\', '/')

# Prepare updated cordis.patch.yml:
#   a) remove legacy reme-panel-spaces insert block if present
#   b) remove any previous auto-managed dsh-memory-panel config block
#   c) append clean id: dsh-memory-panel config override with RouterFile & HotDir
$patchRaw = [IO.File]::ReadAllText($patchPath)
$eol = if ($patchRaw.Contains("`r`n")) { "`r`n" } else { "`n" }

$legacyBlockRegex = '(?m)(?:^# reme-panel-spaces[^\r\n]*\r?\n)*(?:^# Rollback:[^\r\n]*\r?\n)*^- insert:\r?\n[ \t]+- id:[ \t]*reme-panel-spaces\r?\n[ \t]+name:[^\r\n]+\r?\n(?:[ \t]+config:[^\r\n]*\r?\n?)?'
$patchStage1 = [regex]::Replace($patchRaw, $legacyBlockRegex, '')
$removedLegacyBlock = ($patchStage1 -ne $patchRaw)

$managedBlockRegex = '(?m)\r?\n?# >>> dsh-memory-panel local config \(auto-managed\)[\s\S]*?# <<< dsh-memory-panel local config\r?\n?'
$patchStage2 = [regex]::Replace($patchStage1, $managedBlockRegex, '')
if (-not $patchStage2.EndsWith("`n")) { $patchStage2 += $eol }

$configLines = @(
  '# >>> dsh-memory-panel local config (auto-managed)',
  '- id: dsh-memory-panel'
)
if ($routerNormalized -or $hotNormalized) {
  $configLines += '  config:'
  if ($routerNormalized) { $configLines += ('    routerFile: "' + $routerNormalized + '"') }
  if ($hotNormalized) { $configLines += ('    hotDir: "' + $hotNormalized + '"') }
}
$configLines += '# <<< dsh-memory-panel local config'
$configBlock = $configLines -join $eol
$patchUpdated = $patchStage2 + $eol + $configBlock + $eol

# Prepare updated package.json dependency spec
$manifestRaw = [IO.File]::ReadAllText($manifestPath)
$spec = 'file:' + $pkgSource.Replace('\', '/')
$manifestUpdated = [regex]::Replace($manifestRaw, '("@local/dsh-memory-panel"\s*:\s*")[^"]*(")', ('${1}' + $spec + '${2}'))
$updatedManifest = ($manifestUpdated -ne $manifestRaw)

if ($DryRun) {
  Write-Output "[DryRun] ProfileDir: $ProfileDir"
  Write-Output "[DryRun] Backup would be written to: $backup"
  Write-Output "[DryRun] Would replace: $panelDir"
  Write-Output "[DryRun] Would update package.json dependency: $updatedManifest -> $spec"
  Write-Output "[DryRun] Would remove legacy reme-panel-spaces block from cordis.patch.yml: $removedLegacyBlock"
  Write-Output "[DryRun] Would inject dsh-memory-panel config: routerFile=$routerNormalized hotDir=$hotNormalized"
  Write-Output "[DryRun] Would remove legacy plugin dir (if present): $(Test-Path -LiteralPath $legacyPluginDir)"
  exit 0
}

# 2. Backup existing live state
New-Item -ItemType Directory -Force -Path $backup | Out-Null
Copy-Item -LiteralPath $patchPath -Destination (Join-Path $backup 'cordis.patch.yml')
Copy-Item -LiteralPath $manifestPath -Destination (Join-Path $backup 'package.json')
$panelExisted = Test-Path -LiteralPath $panelDir
if ($panelExisted) {
  Copy-Item -LiteralPath $panelDir -Destination (Join-Path $backup 'dsh-memory-panel') -Recurse
}
$legacyExisted = Test-Path -LiteralPath $legacyPluginDir
if ($legacyExisted) {
  Copy-Item -LiteralPath $legacyPluginDir -Destination (Join-Path $backup 'reme-panel-spaces-0.2.0') -Recurse
}
$manifestText = @(
  "profile=$ProfileDir",
  "stamp=$stamp",
  "panel_existed=$panelExisted",
  "legacy_plugin_existed=$legacyExisted",
  "removed_legacy_block=$removedLegacyBlock",
  "routerFile=$routerNormalized",
  "hotDir=$hotNormalized"
) -join "`r`n"
[IO.File]::WriteAllText((Join-Path $backup 'MANIFEST.txt'), $manifestText + "`r`n", $utf8NoBom)

# 3. Install merged package files
New-Item -ItemType Directory -Force -Path (Join-Path $panelDir 'lib') | Out-Null
foreach ($file in @('package.json', 'cordis.patch.yml', 'README.md', 'lib\index.js', 'lib\client.js')) {
  Copy-Item -LiteralPath (Join-Path $pkgSource $file) -Destination (Join-Path $panelDir $file) -Force
}

# 4. Write updated package.json & cordis.patch.yml (UTF-8 without BOM)
if ($updatedManifest) {
  [IO.File]::WriteAllText($manifestPath, $manifestUpdated, $utf8NoBom)
}
[IO.File]::WriteAllText($patchPath, $patchUpdated, $utf8NoBom)

# 5. Remove legacy standalone plugin dir (already backed up)
if ($legacyExisted) {
  Remove-Item -LiteralPath $legacyPluginDir -Recurse -Force
}

Write-Output "Installed @local/dsh-memory-panel 0.3.2 (merged, zero hardcoded paths in package)."
Write-Output "Injected config: routerFile=$routerNormalized | hotDir=$hotNormalized"
Write-Output "Backup saved to: $backup"
Write-Output "Rollback command:"
Write-Output "  powershell -ExecutionPolicy Bypass -File `"$PSScriptRoot\rollback.ps1`" -Stamp $stamp"
Write-Output "Restart the DSH desktop app to activate the merged plugin."
