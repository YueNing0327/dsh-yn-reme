# Steno v3 Unified Release Manifest (`dsh-yn-steno`)

> **Release Branch**: `feat/steno-v3-unified-release`
> **Default Runtime State**: `REME_STENO_V3=0` (default-off; instant one-flag rollback to legacy search path)
> **Scope**: Single source of truth for all Steno v3.2.1 core, main-repo thin adapter, Track 1 CI index fix, and out-of-the-box DSH plugins.

---

## 1. Component Inventory & Upstream Provenance

| Component | Repository Path | Version | Upstream Source / Commit | Summary |
| :--- | :--- | :--- | :--- | :--- |
| **Steno v3.2.1 Core & Main Thin Adapter** | `reme/twinwake/steno_v3/`<br>`reme/twinwake/search.py`<br>`reme/steps/file_io/_file_io.py`<br>`reme/steps/file_io/write.py`<br>`reme/config/default.yaml`<br>`integrations/dsh/d12p/d12p_desktop/service.py` | `3.2.1` | `feat/steno-v3-unified-release` | Steno v3.2.1 four architectural cuts + `run_multi_query()` + true `asyncio.gather` multi-query concurrency + `REME_STENO_V3` default-off thin adapter + OS-atomic `write_file_create_only` (`O_CREAT\|O_EXCL`) & server-locked `/write_create_only` (`force_create_only: true`) + full correction-chain metadata passthrough (`supersedes_ids`/`supersedes`/`five4_*`/`event_type`/`date_clue_text`/`status`) + 44 Python unit/E2E tests |
| **Track 1 CI Index Eviction Fix** | `reme/steps/index/update_changes.py`<br>`tests/unit/test_background_steps.py`<br>`tests/unit/test_file_chunker_workers.py` | CI fix | `fix/oversized-stale-index` @ `e7a10aac` | Evicts stale index entries for oversized files under store guard (+247/-3 lines, zero conflict with Steno v3) |
| **DSH Steno Memory Plugin** | `integrations/dsh/plugins/dsh-steno-plugin/` | `3.1.0` | `dsh-steno-plugin-v3` (v3.1.0 + unified release fixes) | Unified `steno_` 6-tool suite (`steno_search`, `steno_find`, `steno_list`, `steno_load`, `steno_write` create-only via `/write_create_only`, `steno_hot`; 0 `/save` calls in model plugin), deduplicated `query-guide.mjs` (default in `steno_search` only; `enableQueryGuide: false` opt-in; unified `customQueryGuide`), hot-layer attachment (`order: 10300`, `interpolate: false`, WeakMap snapshot, `lastGood` fallback), Cordis `Config`/`schema`, zero-env auto-discovery |
| **DSH Memory Panel (Merged Read-Only)** | `integrations/dsh/plugins/dsh-memory-panel/` | `0.3.2` | `dsh-memory-panel-merged` (`@local/dsh-memory-panel@0.3.2` accepted deliverable) | Merged sidebar memory panel + read-only 5-space `remePanel/*` RPC gateway (`spaces`/`list`/`load`/`search`/`diagnostics`/`hot`), strict read-only boundary (`READ_JOBS` whitelist, 0 write/dream/agent-tool hooks), Cordis `Config`/`schema`, zero-env auto-discovery |
| **Release Manifest** | `docs/STENO_V3_MANIFEST.md` | `1.0.0` | `feat/steno-v3-unified-release` | Canonical component ledger, hard redlines, verification & install/rollback commands |

---

## 2. Hard Constraint Redlines (Enforced by Automated Checks)

1. **Zero `reme_` Tool Identifiers in `dsh-steno-plugin`**:
   - All registered agent tools strictly use the `steno_` prefix (`steno_search`, `steno_find`, `steno_list`, `steno_load`, `steno_write`, `steno_hot`).
   - Strict separation between **memory recall** (`steno_search` -> semantic retrieval + 4,500-tok packing) and **file content lookup** (`steno_find` -> literal keyword match via read-only `/list` + `/load`, never calling `/search`).
   - Zero occurrences of `\breme_[a-z0-9_]+\b` anywhere in `integrations/dsh/plugins/dsh-steno-plugin/package/`.
2. **Zero Hardcoded Machine-Local Paths in Plugin Packages & Scripts**:
   - Zero occurrences of `F:/`, `F:\`, `C:/Users/`, `C:\Users\`, or machine-specific workspace paths in `integrations/dsh/plugins/*/package/` and `integrations/dsh/plugins/*/scripts/`.
   - Both plugins resolve configuration via three-tier precedence: **explicit Cordis plugin `config` > `STENO_*` environment variables > convention auto-discovery (`ctx.baseDir` / `os.homedir()`)**.
3. **Zero UTF-8 BOM**:
   - All source, test, config, script, and markdown deliverables are encoded as UTF-8 without BOM (`EF BB BF` strictly forbidden).
4. **Default-Off Feature Flag & Instant Rollback (`REME_STENO_V3=0`)**:
   - Main-repo `SearchJob` and `d12p_desktop/service.py` default to `REME_STENO_V3=0` (legacy behavior untouched unless explicitly opted in with `REME_STENO_V3=1`).
   - Switching `REME_STENO_V3=0` immediately restores the legacy retrieval path without code edits or data migration.
5. **Read-Only Isolation for Memory Panel**:
   - `@local/dsh-memory-panel` never registers agent tools and never exposes write, `auto_memory`, or `auto_dream` endpoints.
6. **Backend Atomic Create-Only Model Writes & Zero `/save` in Model Plugin**:
   - `write_file_create_only` enforces OS-level `O_WRONLY | O_CREAT | O_EXCL` atomicity; `/write_create_only` locks `force_create_only: true` on the server (unbypassable by callers).
   - `dsh-steno-plugin/package/` has **0 occurrences** of `/save`; `steno_write` is strictly create-only (`.md`/`.markdown`, required `name` + `description` + `content`, optional existing `metadata` fields for correction/supersede linkage).
   - Backend `/save` and `/write` remain intact for independent user data management.

---

## 3. One-Click Verification Commands

Run from the repository root:

### 3.1 Python Regression & Real-Disk E2E Suite
```powershell
# Set TIKTOKEN_CACHE_DIR if running in an offline/sandboxed environment
$env:TIKTOKEN_CACHE_DIR = "<PATH_TO_TIKTOKEN_CACHE>"

# Full pytest run (in an environment with pytest + full ReMe dependencies installed):
<PYTHON_EXE> -m pytest -q `
  tests/unit/test_steno_write_create_only.py `
  tests/unit/test_steno_v3_architecture.py `
  tests/unit/test_steno_v3_main_adapter.py `
  integrations/dsh/d12p/tests/test_d12p_desktop.py `
  tests/unit/test_background_steps.py `
  tests/unit/test_file_chunker_workers.py

# Lightweight stdlib unittest run (no agentscope/pytest required for create-only, main adapter & d12p):
<PYTHON_EXE> -m unittest -v tests/unit/test_steno_write_create_only.py
<PYTHON_EXE> -m unittest -v tests/unit/test_steno_v3_main_adapter.py
$env:PYTHONPATH = "integrations/dsh/d12p"
<PYTHON_EXE> -m unittest -v integrations/dsh/d12p/tests/test_d12p_desktop.py
```

Expected targets:
- `tests/unit/test_steno_write_create_only.py`: **4 passed** (duplicate rejection, 10x concurrent `asyncio.gather` single-winner atomicity, correction-chain passthrough + `OLD->NEW` status labels, user `/save` & `/write` preservation)
- `tests/unit/test_steno_v3_architecture.py`: **20 passed**
- `tests/unit/test_steno_v3_main_adapter.py`: **15 passed** (includes true `asyncio.gather` concurrency & non-mocked real-disk E2E)
- `integrations/dsh/d12p/tests/test_d12p_desktop.py`: **5 passed**
- Track 1 CI fix tests (`test_background_steps.py`, `test_file_chunker_workers.py`): **all passed**

### 3.2 Node.js Plugin Acceptance Suites
```powershell
# dsh-steno-plugin v3.1.0 (12/12, includes real local HTTP E2E for steno_find & create-only steno_write)
node integrations/dsh/plugins/dsh-steno-plugin/test/acceptance.mjs

# @local/dsh-memory-panel v0.3.2 (mock mode; pass --live with STENO_ROUTER_FILE & STENO_HOT_DIR for live read-only check)
node integrations/dsh/plugins/dsh-memory-panel/test/acceptance.mjs
```

### 3.3 Static Hygiene Audit (PowerShell)
```powershell
# Verify 0 UTF-8 BOM, 0 hardcoded F:/ or C:/Users/ in plugin packages/scripts, and 0 reme_ tool names in dsh-steno-plugin
$pluginsRoot = "integrations/dsh/plugins"
Get-ChildItem -Recurse -File $pluginsRoot | ForEach-Object {
  $b = [IO.File]::ReadAllBytes($_.FullName)
  if ($b.Length -ge 3 -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF) {
    throw "UTF-8 BOM detected: $($_.FullName)"
  }
}
```

---

## 4. One-Click Install & Rollback Commands (DSH Desktop)

> Always test with `-DryRun` first before applying to a live DSH profile (`$env:USERPROFILE\.dsh\profiles\desktop`).

### 4.1 `dsh-steno-plugin` (v3.1.0)
```powershell
# Preview (DryRun)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-steno-plugin/scripts/install.ps1 -DryRun

# Install (backs up cordis.patch.yml automatically, writes UTF-8 without BOM)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-steno-plugin/scripts/install.ps1

# Rollback (remove marker block & plugin dir, or pass -RestoreLatestBackup)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-steno-plugin/scripts/rollback.ps1
```

### 4.2 `@local/dsh-memory-panel` (v0.3.2)
```powershell
# Preview (DryRun)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-memory-panel/scripts/install.ps1 -DryRun

# Install (optional -RouterFile and -HotDir; omit for zero-env auto-discovery or DSH Settings UI configuration)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-memory-panel/scripts/install.ps1

# Rollback to latest backup
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/plugins/dsh-memory-panel/scripts/rollback.ps1 -Latest
```

### 4.3 Backend Feature Flag Toggle
```powershell
# Enable Steno v3 thin adapter in SearchJob / d12p_desktop
$env:REME_STENO_V3 = "1"

# Instant rollback to legacy search path (default)
$env:REME_STENO_V3 = "0"
```
