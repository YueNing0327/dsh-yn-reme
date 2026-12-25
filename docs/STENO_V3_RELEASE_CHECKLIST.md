# Steno v3 DSH Community Marketplace Release Checklist

> **Branch**: `feat/steno-v3-unified-release`
> **Target Package**: `@yuening0327/dsh-steno-plugin` (`3.1.0`) in `integrations/dsh/`
> **Reference Ledger**: `F:/肥龙专用/reports/进度看板.md` (lines 414–429, `2026-12-25 · 记忆系统待办`)

---

## 1. Market Listing & Product Identity

- [x] **Independent package identity (`integrations/dsh/package.json` & `package-lock.json`)**:
  - Updated from upstream `@agentscope-ai/reme-dsh-plugin@0.1.4` to `@yuening0327/dsh-steno-plugin@3.1.0`.
  - Repository URL updated to `git+https://github.com/YueNing0327/dsh-yn-steno.git` (`directory: "integrations/dsh"`).
  - Zero `@agentscope-ai/reme-dsh-plugin` references in `package.json`, `cordis.patch.yml`, `index.mjs`, `client.js`, or install instructions.
- [x] **Upstream attribution, license & real differences documented**:
  - Preserved Apache-2.0 base attribution (`agentscope-ai/ReMe`), hybrid MITNC-1.0 scope (`LICENSE`, `THIRD_PARTY.md`), and side-by-side differences table in `integrations/dsh/README.md` & `integrations/dsh/README_ZH.md`.
- [x] **Bundle consistency (`package.json`, `dsh.bundle.patch`, `cordis.patch.yml`, Host/Client entrypoints)**:
  - `main: "./index.mjs"`, `exports["./client"]: "./client.js"`, `dsh.bundle.patch: "./cordis.patch.yml"`.
  - Pure ESM Host + zero-bundler Web client (`window.__ModuleLoader__.load({ id: "@yuening0327/dsh-steno-plugin" })`); verified via `npm pack` into `.tgz` (`yuening0327-dsh-steno-plugin-3.1.0.tgz`, 34 files).
- [ ] **GitHub repository metadata (human/maintainer action on GitHub)**:
  - Add topic `dsh-plugin` to `YueNing0327/dsh-yn-steno` and publish GitHub Release `v3.1.0` with the `.tgz` asset (optional if using source install).

---

## 2. Tool Standardization & Separation of Concerns

- [x] **Unified `steno_` prefix & non-duplicating legacy compatibility**:
  - Default registration exposes 6 tools: `steno_search`, `steno_find`, `steno_list`, `steno_load`, `steno_write`, `steno_hot`.
  - Zero `reme_` identifiers in `integrations/dsh/plugins/dsh-steno-plugin/package/` (enforced by automated acceptance test).
  - Top-level `integrations/dsh/index.mjs` provides opt-in `enableLegacyRemeAlias: true` (default `false`) that forwards `reme_search` to Steno v3 and skips registration if `reme_search` already exists (no duplicate display/execution, never overwrites host/upstream tools).
  - Note: `codex_sessions` / `codex_transcript` remain separate client-specific transcript adapters outside the core Steno memory plugin.
- [x] **Separation of responsibilities & write safety**:
  - `steno_search`: semantic memory recall + 4,500-token packing.
  - `steno_find`: literal keyword search via read-only `/list` + `/load` (never calls `/search`).
  - `steno_write`: OS-atomic create-only via `/write_create_only` (`O_CREAT|O_EXCL`, `409` on conflict, 0 `/save` calls in model plugin).
  - `dsh-memory-panel`: strictly read-only (`READ_JOBS` whitelist, 0 write/dream/agent-tool hooks).
- [x] **Unified interface & 4,500-token budget**:
  - Single (`query`) and multi-query (`query` + `queries[]`) share `steno_search`; deduplicated with `q_0` preserved, true `asyncio.gather` concurrency, single <= 4,500-token memory pack.
  - `steno_list` / `steno_find` / `steno_load` explicitly mark truncation.
- [x] **Tool descriptions & query guidance**:
  - General neutral query guidance embedded in `steno_search` description (visible before tool selection; no duplicate system-prompt injection by default; `enableQueryGuide: false` opt-in).
- [ ] **Cross-client real-call matrix (Codex / Antigravity / DSH)**:
  - DSH Host + local HTTP E2E verified; Codex & Antigravity cross-client live acceptance remains tracked for post-merge integration testing.

---

## 3. Release Acceptance & Clean Environment Verification

- [x] **Steno v3.2.1 engine & Track 1 CI oversized-stale-index fix integrated**:
  - Both Steno v3.2.1 (`99fc7f50`, `e4602683`, `1525be6a`, `5de2cc2c`, `99772f7e`) and Track 1 CI fix (`fix/oversized-stale-index` @ `e7a10aac`) are present on `feat/steno-v3-unified-release`.
- [x] **Relaxed peerDependencies & zero hardcoded host paths**:
  - `integrations/dsh/package.json` uses broad optional peer ranges (`@deepseek-ai/cordis >=4.0.0 <5.0.0`, `@deepseek-ai/dsh-* >=0.1.7-rc.2 <1.0.0`, `node >=20.0.0`).
  - Zero `F:\` / `C:\Users\1` paths in `integrations/dsh/index.mjs`, `client.js`, `scripts/bootstrap.*`, and `plugins/*/package/`.
- [x] **Zero-manual-setup bootstrap & bilingual documentation**:
  - Added `integrations/dsh/scripts/bootstrap.ps1` (Windows) and `bootstrap.sh` (Linux/macOS) handling Python >= 3.11 venv, Steno backend install, 0.6B v2 distilled model cache (`YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl`), workspace templates, and backend startup with `REME_STENO_V3=1` and `STENO_EMBEDDING_ENABLED=1`.
  - Completed bilingual `integrations/dsh/README.md` (EN) and `integrations/dsh/README_ZH.md` (ZH).
- [x] **Local Node acceptance & `npm pack` verification**:
  - `dsh-steno-plugin/test/acceptance.mjs`: **12/12 PASS**
  - `dsh-memory-panel/test/acceptance.mjs`: **11/11 PASS**
  - `tests/steno-suite.test.mjs`: **5/5 PASS**
  - `scripts/verify-pack.mjs`: **PASS** (`yuening0327-dsh-steno-plugin-3.1.0.tgz`, 34 files)
- [ ] **Fresh Windows Sandbox end-to-end live acceptance**:
  - Pending execution inside an isolated Windows Sandbox VM: full `bootstrap.ps1` Python install + 0.6B v2 model download + live DSH desktop install from `.tgz` + real read/write/cross-session recall/rollback/uninstall verification + UI screenshots.

---

## 4. Submission & PR #4 Merge Relationship Note

- [x] **Awesome-DSH-Plugin catalog draft prepared locally**:
  - Drafted at `docs/marketplace/YueNing0327__dsh-yn-steno--integrations-dsh.yml` (NOT submitted yet).
- [ ] **PR #4 & Branch Merge Relationship**:
  - `feat/steno-v3-unified-release` already incorporates the Track 1 CI oversized-stale-index eviction fix (`fix/oversized-stale-index` @ `e7a10aac`, tracked in PR #4) alongside Steno v3.2.1 and the unified DSH plugin release.
  - **Recommended merge order**: Merge PR #4 (or confirm its commit `e7a10aac` is merged into `main` first so Python CI 3.11–3.14 turns green on `main`), then rebase/fast-forward or merge `feat/steno-v3-unified-release` into `main` (git will cleanly deduplicate the shared Track 1 fix commit with zero conflicts).
  - After `main` is updated and verified in a clean Windows Sandbox, submit a PR to `awesome-dsh-plugin/awesome-dsh-plugin` adding **only** `data/plugins/YueNing0327__dsh-yn-steno--integrations-dsh.yml` (do not edit generated READMEs).
