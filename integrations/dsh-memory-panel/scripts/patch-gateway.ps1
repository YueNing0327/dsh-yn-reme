#Requires -Version 5
<#
  Add read-only list/load/search RPCs to the installed ReMe status gateway.
  Reapply after ReMe upgrades. Back up each changed input by SHA-256, and
  preserve status-gateway.js.orig for the existing full gateway rollback.
#>
param(
  [string]$PluginDir = (Join-Path $env:USERPROFILE '.dsh\profiles\desktop\node_modules\@agentscope-ai\reme-dsh-plugin'),
  [string]$BackupDir = (Join-Path $PSScriptRoot '..\backup')
)

$ErrorActionPreference = 'Stop'
$target = Join-Path $PluginDir 'dist\status-gateway.js'
$text = [IO.File]::ReadAllText($target)
$patched = $text
$nl = if ($text.Contains([string][char]13 + [char]10)) { [string][char]13 + [char]10 } else { [string][char]10 }

function Replace-Once([string]$Source, [string]$Anchor, [string]$Replacement) {
  $start = $Source.IndexOf($Anchor, [StringComparison]::Ordinal)
  if ($start -lt 0 -or $Source.IndexOf($Anchor, $start + $Anchor.Length, [StringComparison]::Ordinal) -ge 0) {
    throw "unexpected gateway layout: expected one anchor: $Anchor"
  }
  return $Source.Remove($start, $Anchor.Length).Insert($start, $Replacement)
}

$runtimeDecl = '    let _runtime_decorators;'
$runtimeDecorate = '            __esDecorate(this, null, _runtime_decorators, { kind: "method", name: "runtime", static: false, private: false, access: { has: obj => "runtime" in obj, get: obj => obj.runtime }, metadata: _metadata }, null, _instanceExtraInitializers);'
$classEnd = [regex]::Match($text, '(?m)^    \};\r?\n\}\)\(\);(?=\r?$)').Value
if (-not $classEnd) { throw 'unexpected gateway layout: missing class end' }
$methods = [ordered]@{
  list = @'
        list() {
            const client = this.ctx.remeMemory?.client;
            if (typeof client?.listFiles !== "function") {
                return { ok: false, status: 0, error: "ReMe client is unavailable" };
            }
            return client.listFiles("");
        }
'@
  load = @'
        load(input) {
            const path = input?.path;
            if (typeof path !== "string" || !/\.(md|markdown|txt|ya?ml)$/i.test(path)
                || /[:\\\x00-\x1f]/.test(path) || path.split("/").some(part => !part || part === "." || part === "..")) {
                return { ok: false, status: 0, error: "Expected a workspace-relative memory file path" };
            }
            const client = this.ctx.remeMemory?.client;
            if (typeof client?.loadFile !== "function") {
                return { ok: false, status: 0, error: "ReMe client is unavailable" };
            }
            return client.loadFile(path);
        }
'@
  search = @'
        search(input) {
            const query = typeof input === "string" ? input : input?.query;
            const limit = Number.isFinite(input?.limit) ? Math.max(1, Math.min(100, Math.floor(input.limit))) : 20;
            const minScore = Number.isFinite(input?.minScore) ? input.minScore : undefined;
            const client = this.ctx.remeMemory?.client;
            if (typeof client?.search !== "function") {
                return { ok: false, status: 0, answer: "", metadata: {}, error: "ReMe client is unavailable" };
            }
            return client.search(typeof query === "string" ? query : "", { limit, minScore });
        }
'@
}

foreach ($name in $methods.Keys) {
  $body = [regex]::Replace($methods[$name], '\r?\n', $nl)
  if ($patched.Contains(('Remote("{0}")' -f $name))) {
    if ($patched.Contains($body)) { continue }
    if ($name -ne 'search' -or -not $patched.Contains('        search(request = {}) {')) {
      throw "unexpected existing $name RPC layout"
    }
    # Normalize the previous search patch to the SRC gateway's single named input parameter.
    $oldSearch = [regex]::Match($patched, '(?ms)^        search\(request = \{\}\) \{\r?\n.*?^        \}(?=\r?$)')
    if (-not $oldSearch.Success -or -not $oldSearch.Value.Contains('return client.search(String(query), { limit, minScore });')) {
      throw 'unexpected existing search body'
    }
    $patched = Replace-Once $patched $oldSearch.Value $body
    continue
  }

  $decl = '    let _{0}_decorators;' -f $name
  $init = '            _{0}_decorators = [Remote("{0}")];' -f $name
  $decorate = $runtimeDecorate.Replace('_runtime_decorators', ('_{0}_decorators' -f $name)).Replace('"runtime"', ('"{0}"' -f $name)).Replace('obj.runtime', ('obj.{0}' -f $name))
  $patched = Replace-Once $patched $runtimeDecl ($decl + $nl + $runtimeDecl)
  $patched = Replace-Once $patched $runtimeDecorate ($init + $nl + $decorate + $nl + $runtimeDecorate)
  $patched = Replace-Once $patched $classEnd ($body + $nl + $classEnd)
}

if ($patched -ceq $text) {
  Write-Output "already patched: $target"
  return
}

New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
$hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
$backup = Join-Path $BackupDir "status-gateway.js.$hash.bak"
if (-not (Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $target -Destination $backup }
$original = Join-Path $BackupDir 'status-gateway.js.orig'
if (-not $text.Contains('Remote("search")') -and -not (Test-Path -LiteralPath $original)) {
  Copy-Item -LiteralPath $target -Destination $original
}

[IO.File]::WriteAllText($target, $patched)
Write-Output "patched: $target"
Write-Output "backup: $backup"
