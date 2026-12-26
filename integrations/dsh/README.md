# Steno v3 Plugin for DeepSeek Harness (`@yuening0327/dsh-steno-plugin`)

[中文说明](./README_ZH.md)

**Steno v3** (`@yuening0327/dsh-steno-plugin` v3.1.1) is an independent, local-first long-term memory suite for **DeepSeek Harness (DSH)**, developed in [YueNing0327/dsh-yn-steno](https://github.com/YueNing0327/dsh-yn-steno) on top of [AgentScope ReMe](https://github.com/agentscope-ai/ReMe).

A single installation from `integrations/dsh` (source checkout or prebuilt `.tgz` release tarball) delivers:
- **6 unified `steno_*` agent tools**: `steno_search`, `steno_find`, `steno_list`, `steno_load`, `steno_write` (atomic create-only), and `steno_hot`.
- **Hot-layer system prompt attachment** (`order: 10300`, `interpolate: false`, `WeakMap` session snapshot, `lastGood` fallback).
- **Merged read-only 5-space memory sidebar panel** (`remePanel/*` RPC gateway with strict read-only boundary — zero write, `auto_memory`, or `auto_dream` triggers from the panel).
- **Zero-env out-of-the-box auto-discovery** and deterministic first-run bootstrap scripts (`scripts/bootstrap.ps1` and `scripts/bootstrap.sh`).

### 3.1.1 source changes

- On the primary `steno_search` query, Steno prioritizes up to three visible, dated records that are due or conflict with a date in the question. These are candidates, not guaranteed answers. No background alarm or notification is created. Set `STENO_DUE_INDEX_ENABLED=0` in the backend environment and restart to restore the previous search behavior. Dated daily notes such as `daily/YYYY-MM-DD.md` use the local calendar day; future daily files are excluded. Undated notes remain searchable without inventing a due date.
- Warm searches reuse indexes and tokenization work. Packing checks rendered token costs while retaining the 4,500-token hard limit and revocation checks.
- To upgrade an existing installation, stop its workspace backend before running the new bundle's bootstrap script. This refreshes the bundled Python code even when its upstream version is unchanged. Replacing the frontend alone does not upgrade a running backend. The 3.1.0 download examples below refer to the earlier release.

---

## 1. Attribution, License & Differences vs Upstream ReMe

### Upstream Attribution & Hybrid License
- **Upstream Base**: Built on [agentscope-ai/ReMe](https://github.com/agentscope-ai/ReMe) (Copyright 2025 Alibaba Group), whose original code and derivative modifications remain under [Apache License 2.0](../../LICENSE-APACHE).
- **Steno Original Modules**: Independently developed Steno v3 retrieval/packing modules, D12P reader & inference weights, `dsh-steno-plugin`, and `dsh-memory-panel` (Copyright 2026 YueNing0327) are licensed under the [MIT + NO CLAUDE License (`MITNC-1.0`)](../../LICENSE-MITNC). See [LICENSE](../../LICENSE) and [THIRD_PARTY.md](../../THIRD_PARTY.md) for the exact scope and third-party notices (TwinWake MIT, Ornn MIT, lunar-python/tiktoken MIT).

### Key Differences vs Upstream `@agentscope-ai/reme-dsh-plugin`

| Dimension | Upstream `@agentscope-ai/reme-dsh-plugin` | Steno v3 (`@yuening0327/dsh-steno-plugin`) |
| --- | --- | --- |
| **Package & Repository** | `@agentscope-ai/reme-dsh-plugin` (`agentscope-ai/ReMe`) | `@yuening0327/dsh-steno-plugin` (`YueNing0327/dsh-yn-steno`) |
| **Agent Tools** | Single `reme_search` tool | 6 separated `steno_*` tools (`steno_search`, `steno_find`, `steno_list`, `steno_load`, `steno_write`, `steno_hot`) + opt-in legacy `reme_search` alias |
| **Retrieval & Budget** | Standard ReMe single-query search | Steno v3.2.1 four-cut architecture, true `asyncio.gather` multi-query concurrency (`query` + `queries[]`), source provenance + deduplication, strict 4,500-token evidence packing |
| **Write Safety** | Backend `/save` / `/write` | Model tool `steno_write` is strictly OS-atomic create-only (`O_CREAT\|O_EXCL` via `/write_create_only`, 0 `/save` calls in model plugin) with correction-chain metadata (`supersedes_ids`, `event_type`, `date_clue_text`) |
| **Hot Layer** | None (session guidance only) | Built-in hot-layer injector (`rules.json`, `persona.json`, `public.json`) + `steno_hot` inspection tool |
| **Sidebar Panel** | Status & Settings page | Merged read-only 5-space sidebar browser (notes, backlinks, hot layer, diagnostics) with strict `READ_JOBS` whitelist |
| **Build & Install** | Requires TypeScript + esbuild build step | Pure ESM host (`index.mjs`) + zero-bundler browser module (`client.js`); works directly from source or `.tgz` |
| **Instant Rollback** | N/A | One-flag backend rollback (`REME_STENO_V3=0`) restores legacy search path with zero data migration |

---

## 2. Installation

### Option A: Zero-Manual-Setup Bootstrap (Recommended for Fresh Windows / Linux / macOS)

The bootstrap script creates an isolated Python virtual environment, installs the Steno backend, prepares the 0.6B v2 embedding model cache, initializes workspace templates (`daily/`, `digest/`, `hot/rules.json`, `hot/persona.json`, `.env`), and starts the backend with `REME_STENO_V3=1`:

**Windows (PowerShell 5.1+):**
```powershell
# Preview first (no changes written)
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1 -DryRun

# Full setup + register plugin into default DSH desktop profile
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1 -InstallPlugin
```

**Linux / macOS:**
```bash
bash integrations/dsh/scripts/bootstrap.sh --dry-run
bash integrations/dsh/scripts/bootstrap.sh
```

### Option B: Install from Source Checkout into DSH

```bash
dsh plugin --profile desktop add /path/to/dsh-yn-steno/integrations/dsh
```

### Option C: Install from GitHub Release Prebuilt `.tgz`

Download `yuening0327-dsh-steno-plugin-3.1.0.tgz` from [GitHub Releases](https://github.com/YueNing0327/dsh-yn-steno/releases) and install:

```bash
dsh plugin --profile desktop add ./yuening0327-dsh-steno-plugin-3.1.0.tgz
```

If you built the current source bundle locally, install it from its output directory:

```sh
dsh plugin --profile desktop add ./yuening0327-dsh-steno-plugin-3.1.1.tgz
```

The package declares `cordis.patch.yml` via `package.json#dsh.bundle.patch` (mounting `@yuening0327/dsh-steno-plugin` in an isolated `stenoMemory` scope) and exposes its web sidebar via `package.json#dsh.client` (`./client.js`).

---

## 3. Configuration

Configuration follows a deterministic three-tier precedence (zero hardcoded machine paths):
1. **Explicit Cordis plugin config** (DSH Settings UI or profile `cordis.patch.yml`)
2. **Environment variables** (`STENO_*`)
3. **Out-of-the-box convention auto-discovery** (`<ctx.baseDir>/steno/hot`, `<ctx.baseDir>/steno/router.cjs`, `~/.dsh/profiles/desktop/steno/...`)

| Config Key | Env Variable | Default | Description |
| --- | --- | --- | --- |
| `endpoint` | `STENO_ENDPOINT` | `http://127.0.0.1:3457` | Steno HTTP backend URL (no embedded credentials, query, or fragment). |
| `authToken` | `STENO_API_TOKEN` | `""` | Optional API token sent via `tokenHeader`. |
| `tokenFile` | `STENO_TOKEN_FILE` | `""` | Optional absolute path to a file containing the API token. |
| `tokenHeader` | `STENO_TOKEN_HEADER` | `X-ReMe-API-Token` | HTTP header carrying the instance token. |
| `language` | `STENO_LANGUAGE` | `zh` | Tool guidance language (`zh` or `en`). |
| `searchLimit` | `STENO_SEARCH_LIMIT` | `5` | Default result limit for `steno_search` (1–50). |
| `maxQueries` | `STENO_MAX_QUERIES` | `8` | Max sub-queries per `steno_search` call (1–16). |
| `hotEnabled` | `STENO_HOT_ENABLED` | `true` | Enable hot-layer system prompt attachment (`order: 10300`). |
| `hotDir` | `STENO_HOT_DIR` | auto-discovered | Directory holding `rules.json`, `persona.json`, `public.json`. |
| `enableWriteTools` | `STENO_ENABLE_WRITE_TOOLS` | `true` | Register `steno_write` (atomic create-only). |
| `enableHotTool` | `STENO_ENABLE_HOT_TOOL` | `true` | Register `steno_hot`. |
| `enableMemoryPanel` | `STENO_ENABLE_MEMORY_PANEL` | `true` | Mount the merged read-only 5-space sidebar RPC gateway (`remePanel/*`). |
| `routerFile` | `STENO_ROUTER_FILE` | auto-discovered | Optional 5-space router script (`router.cjs`) for multi-space sidebar browsing. |
| `enableLegacyRemeAlias` | `STENO_ENABLE_LEGACY_REME_ALIAS` | `false` | Opt-in compatibility alias `reme_search` forwarding to Steno v3 (skipped if already registered). |
| `rootAgentsOnly` | `STENO_ROOT_AGENTS_ONLY` | `false` | Skip tool execution for subagent sessions when `true`. |

---

## 4. The 6 `steno_*` Tools Reference

| Tool | Role | Access | Backend Endpoint | Notes |
| --- | --- | --- | --- | --- |
| `steno_search` | Semantic long-term memory recall | Read-only | `/search` | Accepts `query` (preserved as `q_0`) + optional `queries[]` for concurrent multi-angle recall; returns a single deduplicated memory pack capped at **4,500 tokens**. |
| `steno_find` | Literal keyword search in notes/summaries | Read-only | `/list` + `/load` | Exact substring matching returning `[path:Lline]` snippets; **never** calls `/search` or semantic packing. |
| `steno_list` | List memory files in workspace | Read-only | `/list` | Supports relative path prefix and `limit` (1–500) with explicit truncation notice. |
| `steno_load` | Read full content of a memory file | Read-only | `/load` | Path-traversal guarded; supports `max_chars` (up to 524,288). |
| `steno_write` | Create a new `.md` note. Only `daily/` and `digest/` are indexed by default; check `indexed` in the receipt. | Create-only | `/write_create_only` | Enforces OS-atomic `O_CREAT\|O_EXCL` on server (`409` on conflict, never overwrites); requires `name`, `description`, `content`; supports correction-chain metadata (`supersedes_ids`, `event_type`, `date_clue_text`, `status`). |
| `steno_hot` | Inspect active hot-layer snapshot | Read-only | Local disk (`hotDir`) | Returns currently loaded `persona`, `rules`, and `public` hot-layer entries without modifying disk. |

> **Legacy Compatibility**: Set `enableLegacyRemeAlias: true` (or `STENO_ENABLE_LEGACY_REME_ALIAS=1`) if existing prompts/workflows still call `reme_search`. It forwards directly to Steno v3 and automatically skips registration if another plugin already registered `reme_search`.

---

## 5. Hardware & 0.6B v2 Embedding Model Requirements

- **OS**: Windows 10/11 (x64, PowerShell 5.1+), Linux (x64/arm64), or macOS (Apple Silicon / Intel).
- **Runtime**: Node.js `>= 20.0.0` (tested on Node 22 and 24), Python `>= 3.11` (3.11–3.14).
- **Local 0.6B v2 Embedding Model**: Default `YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl` (~1.2 GB disk; distilled from `Qwen/Qwen3-Embedding-0.6B`, configurable via `STENO_LOCAL_EMBEDDING_MODEL`; gracefully falls back to BM25-only if `torch`/`transformers` are not installed).
  - **CPU-only**: 4+ CPU cores, >= 4 GB free RAM (8 GB+ system RAM recommended).
  - **GPU (optional)**: >= 2 GB VRAM for accelerated local embedding.
  - **Cache Path**: Defaults to `~/.cache/steno/models` (Windows: `%USERPROFILE%\.cache\steno\models`), configurable via `STENO_MODEL_CACHE_DIR` or `HF_HOME`.
  - **Mirror / Offline**: Set `HF_ENDPOINT=https://hf-mirror.com` before running `bootstrap.ps1` / `bootstrap.sh`, or pass `-SkipModelDownload` and point `EMBEDDING_BASE_URL` in `.env` to a local Ollama / OpenAI-compatible embedding server.

---

## 6. Permissions, Privacy & Outbound API Boundary

- **Local-First Storage**: All memory Markdown files (`daily/`, `digest/`), hot-layer JSONs (`hot/`), and vector/keyword indexes stay on your local disk.
- **Read-Only Sidebar Panel**: The merged sidebar panel (`remePanel/*`) enforces a strict `READ_JOBS` whitelist (`list`, `load`, `search`, `health_check`, `status`) and never writes files, never triggers `auto_memory` or `auto_dream`, and never registers agent tools.
- **Outbound Network Boundary**:
  - The DSH plugin communicates **only** with the configured local `endpoint` (default `http://127.0.0.1:3457`).
  - Outbound traffic from the Python backend occurs **only** when calling the `LLM_BASE_URL` / `EMBEDDING_BASE_URL` you configure in `<workspace>/.env`, or during one-time model download from HuggingFace / `HF_ENDPOINT` when running bootstrap without `-SkipModelDownload`.
  - No telemetry, analytics, or third-party cloud uploads are performed by Steno.

---

## 7. Data Directories

| Path (Default) | Purpose | Created By |
| --- | --- | --- |
| `~/.steno/` | Default Steno backend workspace (`daily/`, `digest/`, `.env`, `.venv/`, `steno-service.log`) | `bootstrap.ps1` / `bootstrap.sh` |
| `~/.steno/hot/` or `<profile>/steno/hot/` | Hot-layer JSON files (`rules.json`, `persona.json`, optional `public.json`) | First-run auto-init |
| `~/.cache/steno/models/` | Local cache for 0.6B v2 embedding model (`STENO_MODEL_CACHE_DIR` / `HF_HOME`) | `bootstrap.ps1` / `bootstrap.sh` |
| `<profile>/backups/` | Automatic backups of `cordis.patch.yml` prior to plugin installation | Install scripts |

---

## 8. Upgrade, Uninstall, Rollback & User Data Preservation

- **Instant Backend Rollback (Zero Data Loss)**:
  Set `REME_STENO_V3=0` in `<workspace>/.env` (or launch environment) and restart the backend service. This immediately restores the legacy retrieval path without touching any memory files.
- **Upgrade**:
  Re-install the new `.tgz` or source directory (`dsh plugin add ...`). Existing `.env`, `daily/`, `digest/`, and `hot/*.json` files are preserved untouched.
- **Uninstall**:
  Remove the plugin via `dsh plugin remove @yuening0327/dsh-steno-plugin` (or run `plugins/dsh-steno-plugin/scripts/rollback.ps1` if installed via script).
  **User Data Preservation**: Uninstalling the plugin or rolling back `cordis.patch.yml` **never deletes** `~/.steno/`, your Markdown memories, or `~/.cache/steno/models/`. Delete those directories manually only if you want a full wipe.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Sidebar shows `503` missing router/hotDir | 5-space `router.cjs` or `hot/` not configured | Set `routerFile` / `hotDir` in DSH Plugin Settings, set `STENO_ROUTER_FILE` / `STENO_HOT_DIR`, or place files in `<profile>/steno/`. Single-workspace `steno_*` tools still work normally. |
| `steno_write` returns `409` / `already_exists` | Target Markdown file already exists | Expected behavior (`steno_write` is atomic create-only to prevent silent overwrites). Choose a new filename and pass `supersedes_ids` in metadata to record a correction chain. |
| Port `3457` conflict on startup | Another service is bound to `127.0.0.1:3457` | Pass `-Port 3458` to `bootstrap.ps1` and set `endpoint: http://127.0.0.1:3458` in plugin config. |
| Offline / slow HuggingFace download | Network restriction or offline sandbox | Set `$env:HF_ENDPOINT = 'https://hf-mirror.com'` or run `bootstrap.ps1 -SkipModelDownload` and configure a local embedding endpoint in `.env`. |
| PowerShell script execution blocked | Windows default `Restricted` policy | Run with `powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1`. |
