# @local/dsh-memory-panel 0.3.2 (Merged)

DSH 桌面左侧栏「记忆」面板与五专区只读 RPC 网关的单一合并安装包（零本机路径硬编码、支持 DSH 设置页直配与约定目录开箱即用）。

## 0.3.2 变更

- **Cordis 配置 Schema（`Config` / `schema`）**：导出标准 Cordis/Schemastery 配置结构，普通用户可直接在 DSH 插件设置界面填写 `routerFile` 与 `hotDir`（支持热更新 `loader/volatile-update`），无需碰环境变量或命令行。
- **三层路径解析（开箱即用）**：`resolvePluginConfig(config, env, ctx)` 按以下优先级解析：
  1. 显式插件 `config`（`config.routerFile` / `config.hotDir`）
  2. 环境变量（`STENO_ROUTER_FILE` / `STENO_HOT_DIR`）
  3. 约定目录只读自动发现（基于 `ctx.baseDir` 与 `os.homedir()` 探测 `<profile>/steno/router.cjs`、`<profile>/steno/hot`、`~/.dsh/steno/...`、`~/.steno/...`）
- 未发现配置时安静返回 `503` 只读提示，不崩溃、不写盘、零本机路径硬编码。

## 0.3.1 变更

- 移除 `lib/index.js` 中所有本机绝对路径硬编码。

## 0.3.0 变更

- 将原独立本地插件 `reme-panel-spaces`（0.2.0）的只读 `remePanel/*` 网关合并进 `@local/dsh-memory-panel` 的宿主入口 `lib/index.js`；严格保留用户显式选区、五专区隔离、只读权限、热层查看；绝不合并会话写入、自动记忆或梦境任务。

## 安装与回滚

请见上层目录 `REPORT.md` 及 `scripts/install.ps1`、`scripts/rollback.ps1`。
