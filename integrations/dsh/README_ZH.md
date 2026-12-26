# Steno v3 DeepSeek Harness 插件使用指南（`@yuening0327/dsh-steno-plugin`）

[English Guide](./README.md)

**Steno v3**（`@yuening0327/dsh-steno-plugin` v3.1.1）是面向 **DeepSeek Harness（DSH）** 的独立、本地优先长期记忆套件，托管于 [YueNing0327/dsh-yn-steno](https://github.com/YueNing0327/dsh-yn-steno)，基于上游 [AgentScope ReMe](https://github.com/agentscope-ai/ReMe) 深度扩展。

从 `integrations/dsh`（源码目录或预构建 `.tgz` 发布包）一次安装，即可获得完整的 Steno v3 套件：
- **6 个统一 `steno_*` 工具**：`steno_search`、`steno_find`、`steno_list`、`steno_load`、`steno_write`（原子只新建）、`steno_hot`。
- **热层系统提示注入**（`order: 10300`、`interpolate: false`、`WeakMap` 会话快照、`lastGood` 降级兜底）。
- **合并版只读五专区记忆侧栏**（`remePanel/*` 只读 RPC 网关，严格白名单隔离，零写入、零自动记忆/梦境触发）。
- **零环境变量自动发现**与确定性首次引导脚本（`scripts/bootstrap.ps1` / `scripts/bootstrap.sh`），适配干净的 Windows Sandbox 环境。

### 3.1.1 源码变更

- `steno_search` 首查时，默认从当前可见且有可靠日期的记忆里找最多三条到期或与问题中的日期冲突的记录，提升排名并带上时间线索。它不是后台闹钟，不主动发通知，也不保证每条候选都能进入最终回答。要恢复原检索行为，在后端进程中设置 `STENO_DUE_INDEX_ENABLED=0` 并重启。 带日期的日记（如 `daily/YYYY-MM-DD.md`）按本地日历处理，未来日期的日记不参与当下检索。无日期笔记仍可普通检索，不推定到期日。
- 缓存热查所需的索引和分词结果，合并重复计算；装箱按实际渲染长度核算，保留 4,500 token 硬上限和撤回检查。
- 从旧包升级时，请先停止对应工作区的后端，再运行新包的引导脚本。即使内置 Python 包的版本号未变，脚本也会刷新该包；只替换前端不会更新运行中的后端。下方 3.1.0 下载示例指向旧版。

---

## 1. 上游署名、许可协议与上游 ReMe 差异说明

### 上游署名与混合协议
- **上游基础**：源自 [agentscope-ai/ReMe](https://github.com/agentscope-ai/ReMe)（Copyright 2025 Alibaba Group），原有代码及其衍生修改继续遵循 [Apache License 2.0](../../LICENSE-APACHE)。
- **Steno 独立自研部分**：Steno v3 检索/装箱模块、D12P 读取器与推理参数、`dsh-steno-plugin`、`dsh-memory-panel`（Copyright 2026 YueNing0327）采用 [MIT + NO CLAUDE License (`MITNC-1.0`)](../../LICENSE-MITNC)。完整范围与第三方组件声明（TwinWake MIT、Ornn MIT、lunar-python/tiktoken MIT）见仓库根目录 [LICENSE](../../LICENSE) 与 [THIRD_PARTY.md](../../THIRD_PARTY.md)。

### 与上游 `@agentscope-ai/reme-dsh-plugin` 的实际区别

| 维度 | 上游 `@agentscope-ai/reme-dsh-plugin` | Steno v3（`@yuening0327/dsh-steno-plugin`） |
| --- | --- | --- |
| **包名与仓库** | `@agentscope-ai/reme-dsh-plugin`（`agentscope-ai/ReMe`） | `@yuening0327/dsh-steno-plugin`（`YueNing0327/dsh-yn-steno`） |
| **Agent 工具** | 仅 1 个 `reme_search` | 6 个职责分离的 `steno_*` 工具（记忆召回、原文关键词定位、列举、读取、原子新建、热层查看）+ 可选旧 `reme_search` 兼容别名 |
| **检索与预算** | 单路基础搜索 | Steno v3.2.1 四刀架构、真 `asyncio.gather` 多路并发（`query` + `queries[]`）、来源去重、严格 **4,500 Token** 原文装箱上限 |
| **写入安全** | 后端 `/save` / `/write` | 模型侧 `steno_write` 严格 OS 原子只新建（`O_CREAT\|O_EXCL` 经 `/write_create_only`，模型插件零 `/save` 调用），支持修正链元数据（`supersedes_ids`、`event_type`、`date_clue_text`） |
| **热层能力** | 无（仅会话使用指引） | 内置热层注入器（`rules.json`、`persona.json`、`public.json`）与 `steno_hot` 只读查看工具 |
| **桌面侧栏** | 状态与设置页 | 合并版只读五专区记忆浏览器（笔记、双链关系图、热层、服务诊断），严格 `READ_JOBS` 只读白名单 |
| **构建与安装** | 需要 TypeScript + esbuild 构建 | 纯 ESM 宿主入口（`index.mjs`）+ 免打包浏览器模块（`client.js`），源码或 `.tgz` 开箱即用 |
| **一键回滚** | 无 | 后端 `REME_STENO_V3=0` 一键切回旧检索路径，零数据迁移 |

---

## 2. 安装指南

### 方式一：零手动配置引导脚本（推荐，适配干净 Windows / Linux / macOS）

引导脚本会自动检测 Python >= 3.11、创建独立 `.venv`、安装 Steno 后端、准备 0.6B v2 向量模型缓存目录、初始化工作区模板（`daily/`、`digest/`、`hot/rules.json`、`hot/persona.json`、`.env`），并以 `REME_STENO_V3=1` 启动本地后端：

**Windows（PowerShell 5.1+）：**
```powershell
# 先预览（不落盘修改）
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1 -DryRun

# 完整初始化并注册插件到默认 DSH 桌面 profile
powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1 -InstallPlugin
```

**Linux / macOS：**
```bash
bash integrations/dsh/scripts/bootstrap.sh --dry-run
bash integrations/dsh/scripts/bootstrap.sh
```

### 方式二：从源码目录安装到 DSH

```bash
dsh plugin --profile desktop add /path/to/dsh-yn-steno/integrations/dsh
```

### 方式三：从 GitHub Release 预构建 `.tgz` 安装

从 [GitHub Releases](https://github.com/YueNing0327/dsh-yn-steno/releases) 下载 `yuening0327-dsh-steno-plugin-3.1.0.tgz` 后安装：

```bash
dsh plugin --profile desktop add ./yuening0327-dsh-steno-plugin-3.1.0.tgz
```

如果从当前源码在本地构建了安装包，请在产物目录执行：

```sh
dsh plugin --profile desktop add ./yuening0327-dsh-steno-plugin-3.1.1.tgz
```

插件包通过 `package.json#dsh.bundle.patch` 声明 `cordis.patch.yml`（在独立 `stenoMemory` 作用域内挂载 `@yuening0327/dsh-steno-plugin`），并通过 `package.json#dsh.client`（`./client.js`）自动注册只读记忆侧栏。

---

## 3. 配置说明

插件配置按三层优先级解析（零本机硬编码路径）：
1. **显式插件配置**（DSH 插件设置界面或 profile 的 `cordis.patch.yml`）
2. **环境变量**（`STENO_*`）
3. **约定目录自动发现**（`<ctx.baseDir>/steno/hot`、`<ctx.baseDir>/steno/router.cjs`、`~/.dsh/profiles/desktop/steno/...`）

| 配置键 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `endpoint` | `STENO_ENDPOINT` | `http://127.0.0.1:3457` | Steno 本地 HTTP 服务地址（不允许内嵌凭据、查询参数或片段）。 |
| `authToken` | `STENO_API_TOKEN` | `""` | 可选实例认证令牌，通过 `tokenHeader` 发送。 |
| `tokenFile` | `STENO_TOKEN_FILE` | `""` | 可选令牌文件绝对路径。 |
| `tokenHeader` | `STENO_TOKEN_HEADER` | `X-ReMe-API-Token` | 携带实例令牌的 HTTP 请求头名称。 |
| `language` | `STENO_LANGUAGE` | `zh` | 工具描述与查询指引语言（`zh` 或 `en`）。 |
| `searchLimit` | `STENO_SEARCH_LIMIT` | `5` | `steno_search` 默认返回条数（1–50）。 |
| `maxQueries` | `STENO_MAX_QUERIES` | `8` | 单次 `steno_search` 允许的最大子查询数（1–16）。 |
| `hotEnabled` | `STENO_HOT_ENABLED` | `true` | 是否启用热层系统提示注入（`order: 10300`）。 |
| `hotDir` | `STENO_HOT_DIR` | 自动发现 | 存放 `rules.json`、`persona.json`、`public.json` 的目录。 |
| `enableWriteTools` | `STENO_ENABLE_WRITE_TOOLS` | `true` | 是否注册 `steno_write`（严格原子只新建）。 |
| `enableHotTool` | `STENO_ENABLE_HOT_TOOL` | `true` | 是否注册 `steno_hot`。 |
| `enableMemoryPanel` | `STENO_ENABLE_MEMORY_PANEL` | `true` | 是否同时挂载合并版只读五专区侧栏网关（`remePanel/*`）。 |
| `routerFile` | `STENO_ROUTER_FILE` | 自动发现 | 可选五专区路由脚本（`router.cjs`），用于侧栏多专区切换。 |
| `enableLegacyRemeAlias` | `STENO_ENABLE_LEGACY_REME_ALIAS` | `false` | 可选旧 `reme_search` 兼容别名（默认关闭；若宿主或上游已注册则自动跳过，不重复展示/执行）。 |
| `rootAgentsOnly` | `STENO_ROOT_AGENTS_ONLY` | `false` | 设为 `true` 时禁止子 Agent 调用记忆工具。 |

---

## 4. 6 个 `steno_*` 工具参考

| 工具名 | 职责定位 | 读写权限 | 后端接口 | 核心特性 |
| --- | --- | --- | --- | --- |
| `steno_search` | 长期记忆语义召回 | 只读 | `/search` | 支持主查询 `query`（固定保留为 `q_0`）与可选 `queries[]` 多路并发补查；合并去重并保留来源，每次请求只返回 1 份不超过 **4,500 Token** 的记忆包。 |
| `steno_find` | 摘要/笔记字面关键词定位 | 只读 | `/list` + `/load` | 逐文件字面子串匹配并返回 `[path:Lline]` 上下文片段；**绝不**调用 `/search` 或记忆装箱。 |
| `steno_list` | 列出工作区记忆文件 | 只读 | `/list` | 支持相对目录前缀与 `limit`（1–500），截断时明确提示。 |
| `steno_load` | 按路径读取完整记忆正文 | 只读 | `/load` | 严格路径穿越校验；支持 `max_chars`（最高 524,288 字符）。 |
| `steno_write` | 仅新建 `.md` 笔记，默认仅索引 `daily/` 和 `digest/`，请查看回执的 `indexed` 字段。 | 仅新建 | `/write_create_only` | 服务端 OS 原子 `O_CREAT\|O_EXCL`（同名返回 `409`，绝不覆盖）；必填 `name`、`description`、`content`，支持修正链元数据（`supersedes_ids`、`event_type`、`date_clue_text`、`status`）。 |
| `steno_hot` | 查看当前生效热层快照 | 只读 | 本地磁盘（`hotDir`） | 只读展示当前加载的 `persona`、`rules`、`public` 热层内容，不写入磁盘。 |

> **旧调用兼容**：如需兼容历史工作流中的 `reme_search`，可在配置中开启 `enableLegacyRemeAlias: true`（或设置 `STENO_ENABLE_LEGACY_REME_ALIAS=1`）。该别名直接转发至 Steno v3，且若检测到已有同名工具则自动跳过，避免重复注册或覆盖宿主工具。

---

## 5. 硬件与 0.6B v2 向量模型要求

- **操作系统**：Windows 10/11（x64，PowerShell 5.1+）、Linux（x64/arm64）或 macOS。
- **运行环境**：Node.js `>= 20.0.0`（已在 Node 22 / 24 验证），Python `>= 3.11`（3.11–3.14）。
- **本地 0.6B v2 向量模型**：默认 `YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl`（磁盘占用约 1.2 GB，基于 `Qwen/Qwen3-Embedding-0.6B` 多教师 MRL 蒸馏，可通过 `STENO_LOCAL_EMBEDDING_MODEL` 覆盖；若未安装 `torch`/`transformers` 则自动安全降级为纯 BM25 检索）。
  - **纯 CPU 运行**：建议 4 核及以上 CPU、>= 4 GB 可用内存（整机建议 8 GB+）。
  - **GPU 加速（可选）**：>= 2 GB 显存即可加速向量编码。
  - **缓存目录**：默认 `~/.cache/steno/models`（Windows 为 `%USERPROFILE%\.cache\steno\models`），可通过 `STENO_MODEL_CACHE_DIR` 或 `HF_HOME` 自定义。
  - **镜像与离线环境**：国内网络可先设置 `$env:HF_ENDPOINT = 'https://hf-mirror.com'` 再运行引导脚本；离线环境可加 `-SkipModelDownload` 并在 `.env` 中配置本地 Ollama 或 OpenAI 兼容向量服务地址。

---

## 6. 权限、隐私与外发 API 边界

- **本地优先存储**：所有日记（`daily/`）、知识库（`digest/`）、热层 JSON（`hot/`）及本地向量/关键词索引全部保存在用户本地磁盘。
- **侧栏严格只读**：合并版记忆侧栏（`remePanel/*`）执行 `READ_JOBS` 白名单（仅允许 `list`、`load`、`search`、`health_check`、`status`），绝不写文件、不触发 `auto_memory` / `auto_dream`、不注册任何 Agent 工具。
- **外发网络边界**：
  - DSH 插件本体**仅**访问配置的本地 `endpoint`（默认 `http://127.0.0.1:3457`）。
  - Python 后端仅在调用用户在 `<workspace>/.env` 中主动配置的 `LLM_BASE_URL` / `EMBEDDING_BASE_URL` 时发出网络请求，或在首次引导（未传 `-SkipModelDownload`）时从 HuggingFace / `HF_ENDPOINT` 拉取模型权重。
  - Steno 不包含任何遥测、埋点或隐藏云端上传。

---

## 7. 数据目录结构

| 默认路径 | 用途 | 创建时机 |
| --- | --- | --- |
| `~/.steno/` | Steno 后端默认工作区（`daily/`、`digest/`、`.env`、`.venv/`、`steno-service.log`） | `bootstrap.ps1` / `bootstrap.sh` |
| `~/.steno/hot/` 或 `<profile>/steno/hot/` | 热层 JSON（`rules.json`、`persona.json`、可选 `public.json`） | 首次启动自动初始化 |
| `~/.cache/steno/models/` | 0.6B v2 向量模型本地缓存（`STENO_MODEL_CACHE_DIR` / `HF_HOME`） | `bootstrap.ps1` / `bootstrap.sh` |
| `<profile>/backups/` | 插件安装前自动备份的 `cordis.patch.yml` | 安装脚本 |

---

## 8. 升级、卸载、一键回滚与用户数据去留

- **后端一键回滚（零数据损失）**：
  在 `<workspace>/.env` 或启动环境中设置 `REME_STENO_V3=0` 并重启后端，即可立即切回旧版检索路径，无需迁移任何数据。
- **升级**：
  直接重新安装新版 `.tgz` 或源码目录（`dsh plugin add ...`）。已有的 `.env`、`daily/`、`digest/`、`hot/*.json` 均保持原样，不会被覆盖。
- **卸载**：
  执行 `dsh plugin remove @yuening0327/dsh-steno-plugin`（若通过脚本安装可执行 `plugins/dsh-steno-plugin/scripts/rollback.ps1`）。
  **用户数据保留承诺**：卸载插件或回滚 `cordis.patch.yml` **绝不会删除** `~/.steno/`、用户的 Markdown 记忆文件或 `~/.cache/steno/models/`；如需彻底清除，请手动删除对应目录。

---

## 9. 故障排查

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| 侧栏提示 `503` 未配置路由或热层目录 | 未配置五专区 `router.cjs` 或 `hotDir` | 在 DSH 插件设置中填写 `routerFile` / `hotDir`，或设置 `STENO_ROUTER_FILE` / `STENO_HOT_DIR`，或放于 `<profile>/steno/`。单工作区下 6 个 `steno_*` 工具仍可正常使用。 |
| `steno_write` 返回 `409` / `already_exists` | 目标 Markdown 文件已存在 | 属预期保护行为（`steno_write` 为原子只新建，防止静默覆盖）。请使用新文件名，并在 metadata 中填写 `supersedes_ids` 记录修正链。 |
| 启动时报 `3457` 端口冲突 | 已有其他进程占用 `127.0.0.1:3457` | 向 `bootstrap.ps1` 传入 `-Port 3458`，并在插件配置中将 `endpoint` 改为 `http://127.0.0.1:3458`。 |
| 模型下载超时或处于离线环境 | 网络受限或无外网 | 设置 `$env:HF_ENDPOINT = 'https://hf-mirror.com'` 后重试，或使用 `bootstrap.ps1 -SkipModelDownload` 并在 `.env` 中配置本地向量服务。 |
| PowerShell 提示禁止运行脚本 | Windows 默认 `Restricted` 执行策略 | 使用 `powershell -NoProfile -ExecutionPolicy Bypass -File integrations/dsh/scripts/bootstrap.ps1` 运行。 |
