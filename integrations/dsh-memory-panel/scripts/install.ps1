#Requires -Version 7
param(
  [string]$ProfileDir = (Join-Path $env:USERPROFILE '.dsh/profiles/desktop'),
  [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$packageName = '@local/dsh-memory-panel'
$source = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$profile = (Resolve-Path -LiteralPath $ProfileDir).Path
$destination = Join-Path $profile 'node_modules/@local/dsh-memory-panel'
$manifestPath = Join-Path $profile 'package.json'
$patchPath = Join-Path $profile 'cordis.patch.yml'
$manifestText = [IO.File]::ReadAllText($manifestPath)
$manifest = ConvertFrom-Json -InputObject $manifestText -AsHashtable -Depth 100
if (-not ($manifest.dsh.profile.bundles -is [array]) -or $null -eq $manifest.dependencies) {
  throw "Not a DSH profile manifest: $manifestPath"
}
if (Test-Path -LiteralPath $destination) {
  $target = Get-Item -LiteralPath $destination
  if (-not $target.PSIsContainer -or ($target.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
      $target.FullName -ne $destination) {
    throw "Unexpected package directory: $destination"
  }
}

$bundles = @($manifest.dsh.profile.bundles)
$selected = @($bundles | Where-Object { $_ -eq $packageName })
$spec = 'file:' + $source.Replace('\', '/')
$manifestChanged = $false
if ($Uninstall) {
  $manifestChanged = $manifest.dependencies.Contains($packageName) -or $selected.Count -gt 0
  $manifest.dependencies.Remove($packageName)
  $manifest.dsh.profile.bundles = @($bundles | Where-Object { $_ -ne $packageName })
} else {
  if ($source -eq $destination) { throw 'Run this installer from the source package directory.' }
  $manifestChanged = $manifest.dependencies[$packageName] -ne $spec -or $selected.Count -ne 1
  $manifest.dependencies[$packageName] = $spec
  if ($selected.Count -ne 1) {
    $manifest.dsh.profile.bundles = @($bundles | Where-Object { $_ -ne $packageName }) + @($packageName)
  }
}

$patchText = [IO.File]::ReadAllText($patchPath)
$oldInsert = '(?m)\r?\n# dsh-memory-panel \(sidebar memory panel\) - added by reme-memory-panel/scripts/install\.ps1\r?\n- insert:\r?\n    - id: dsh-memory-panel\r?\n      name: "@local/dsh-memory-panel"\r?\n      config: \{\}(?=\r?\n|\z)'
$patch = [regex]::Replace($patchText, $oldInsert, '')
if ($patch -match '(?m)^\s*(?:-\s+)?(?:id:\s*dsh-memory-panel|name:\s*["'']?@local/dsh-memory-panel["'']?)\s*$') {
  throw "Remove the custom memory panel entry in $patchPath before continuing."
}

$packageFiles = @('package.json', 'cordis.patch.yml', 'README.md', 'lib/index.js', 'lib/client.js')
if (-not $Uninstall) {
  foreach ($file in $packageFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $source $file) -PathType Leaf)) { throw "Missing package file: $file" }
  }
}
if ($manifestChanged -or $patch -cne $patchText) {
  $stamp = Get-Date -Format 'yyyyMMdd-HHmmssfff'
  foreach ($file in @($manifestPath, $patchPath)) { Copy-Item -LiteralPath $file -Destination "$file.bak-memory-$stamp" }
}

if (-not $Uninstall) {
  New-Item -ItemType Directory -Path (Join-Path $destination 'lib') -Force | Out-Null
  foreach ($file in $packageFiles) {
    Copy-Item -LiteralPath (Join-Path $source $file) -Destination (Join-Path $destination $file) -Force
  }
}
if ($manifestChanged) {
  $eol = if ($manifestText.Contains("`r`n")) { "`r`n" } else { "`n" }
  $json = ConvertTo-Json -InputObject $manifest -Depth 100
  [IO.File]::WriteAllText($manifestPath, ($json -replace '\r?\n', $eol) + $eol)
}
if ($patch -cne $patchText) { [IO.File]::WriteAllText($patchPath, $patch) }
if ($Uninstall) {
  if (Test-Path -LiteralPath $destination) { Remove-Item -LiteralPath $destination -Recurse -Force }
  Write-Output "Removed $packageName from $profile"
} else {
  Write-Output "Installed and selected $packageName in $profile"
}
