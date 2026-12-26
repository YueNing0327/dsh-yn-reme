# Steno v3 DeepSeek Harness 插件使用指南（`@yuening0327/dsh-steno-plugin`）

[English Guide](./README.md)

**Steno**（`@yuening0327/dsh-steno-plugin`，v3.3.0）是面向 **DeepSeek Harness（DSH）** 的独立、本地优先长期记忆套件，托管于 [YueNing0327/dsh-yn-steno](https://github.com/YueNing0327/dsh-yn-steno)，基于上游 [AgentScope ReMe](https://github.com/agentscope-ai/ReMe) 深度扩展。

从 `integrations/dsh`（源码目录或预构建 `.tgz` 发布包）一次安装，即可获得完整的 Steno v3 套件：
- **6 个统一 `steno_*` 工具**：`steno_search`、`steno_find`、`steno_list`、`steno_load`、`steno_write`（原子只新建）、`steno_hot`。
- **热层系统提示注入**（`order: 10300`、`interpolate: false`、`WeakMap` 会话快照、鉴权失败不注入）。
- **合并版只读多空间记忆侧栏**（`remePanel/*` 只读 RPC 网关，严格白名单隔离，零写入、零自动记忆/梦境触发）。
- **零环境变量自动发现**与确定性首次引导脚本（`scripts/bootstrap.ps1` / `scripts/bootstrap.sh`），适配干净的 Windows Sandbox 环境。

### 3.3.0 均衡回填

默认开启 `STENO_BALANCED_REFILL=1`。先固定原包已交付的证据，再用剩余预算和去掉助手标题重复时间省下的空间，补回原句或加入其他获准证据。每一步都按整包计数；授权变化优先处理。L3 支持显式传入 `pruner` 和 `observer`。

让**读取进程**看到 `STENO_BALANCED_REFILL=0`，下一次读取即回到 3.2.1 路径，不改数据。只在另一个终端设置变量不会改变已启动的后端。外接后端请单独升级，按发布页的 SHA-256 核对 `reme-ai 0.4.3` 构建。

### 3.2.1 修复

修复同一行不同片段被误删、跨时区更新错序、已取消事项仍有提示、Codex 画像漏标「避免：」以及 DSH 异常批次阻塞后续写入。

### 3.2.0 客户端变更

- 与 stdio 适配器共用一个 Node ESM 内核。涉及个人历史时，先按用户原始核心问题检索；建议或判断可能被过往事实推翻时再加 1–2 条中性补查，不预设限制存在。按路径、字面行号和正文逐步回查笔记。
- 主动记事传 `title` + `summary`，显式路径传 `path` + `name` + `description` + `content`。更正须新建，并以 `metadata.supersedes_ids` 关联旧记录。两种模式均检查凭证、实际目录、文件锁、SHA-256 去重和本地文件与 HTTP 读回的一致性。外接后端的 `dataDir` 必须对应实际的 `control/`、`memory/`，仅有远程地址时不可假设能写。
- 仍须先把匹配的托管 Python wheel 放入 `vendor/wheels/`，再运行 `npm run pack:check`。打包自动暂存共用内核运行文件，解包逐字节核对并在源码树以外试导入；不要禁用 npm 生命周期脚本。

### 3.2.0 后端预热

Steno v3 HTTP 开始监听后默认在后台准备本地索引，批量计算 BM25 所需统计量，不调用模型生成答案。健康检查可以先返回；预热未结束就查询，仍可能等待建索引。将后端环境变量 `STENO_STARTUP_WARMUP=0` 并重启可恢复按需构建。外接服务须另行更新后端；仅更换插件不会更新已有 Python 环境。

### 3.1.1 后端变更

- `steno_search` 首查时，默认从当前可见且有可靠日期的记忆里找最多三条到期或与问题中的日期冲突的记录，提升排名并带上时间线索。它不是后台闹钟，不主动发通知，也不保证每条候选都能进入最终回答。要恢复原检索行为，在后端进程中设置 `STENO_DUE_INDEX_ENABLED=0` 并重启。 带日期的日记（如 `daily/YYYY-MM-DD.md`）按本地日历处理，未来日期的日记不参与当下检索。无日期笔记仍可普通检索，不推定到期日。
- 缓存热查所需的索引和分词结果，合并重复计算；装箱按实际渲染长度核算，保留 4,500 token 硬上限和撤回检查。


---

## 1. 上游署名、许可协议与上游 ReMe 差异说明

### 上游署名与混合协议
- **上游基础**：源自 [agentscope-ai/ReMe](https://github.com/agentscope-ai/ReMe)（Copyright 2025 Alibaba Group），原有代码及其衍生修改继续遵循 [Apache License 2.0](../../LICENSE-APACHE)。
- **Steno 独立自研部分**：Steno v3 检索/装箱模块、D12P 读取器与推理参数、`dsh-steno-plugin`、`dsh-memory-panel`（Copyright 2026 YueNing0327）采用 [MIT + NO CLAUDE License (`MITNC-1.0`)](../../LICENSE-MITNC)。完整范围与第三方组件声明（TwinWake MIT、Ornn MIT、lunar-python/tiktoken MIT）见仓库根目录 [LICENSE](../../LICENSE) 与 [THIRD_PARTY.md](../../THIRD_PARTY.md)。

### 与上游 `@agentscope-ai/reme-dsh-plugin` 的实际区别

| 维度 | 上游 `@agentscope-ai/reme-dsh-plugin` | Steno v3（`@yuening0327/dsh-steno-plugin`） |
| --- | --- | --- |
| **包名与仓库** | `@agentscope-ai/reme-dsh-plugin`（`agentscope-ai/ReMe`） | `@yuening0327/dsh-steno-plugin`（`YueNing0327/dsh-yn-steno`） |
| **Agent 工具** | 仅 1 个 `reme_search` | 6 个职责分离的 `steno_*` 工具（记忆召回、原文关键词定位、列举、读取、原子新建、热层查看），可选旧前缀 |
| **检索与预算** | 单路基础搜索 | Steno v3 四刀架构、真 `asyncio.gather` 多路并发（`query` + `queries[]`）、来源去重、严格 **4,500 Token** 原文装箱上限 |
| **写入安全** | 后端 `/save` / `/write` | 模型侧 `steno_write` 严格 OS 原子只新建（`O_CREAT\|O_EXCL` 经 `/write_create_only`，模型插件零 `/save` 调用），支持修正链元数据（`supersedes_ids`、`event_type`、`date_clue_text`） |
| **热层能力** | 无（仅会话使用指引） | 内置热层注入器（`rules.json`、`persona.json`、`public.json`）与 `steno_hot` 只读查看工具 |
| **桌面侧栏** | 状态与设置页 | 合并版只读多空间记忆浏览器（笔记、双链关系图、热层、服务诊断），严格 `READ_JOBS` 只读白名单 |
| **构建与安装** | 需要 TypeScript + esbuild 构建 | 纯 ESM 宿主入口（`index.mjs`）+ 免打包浏览器模块（`client.js`），源码或 `.tgz` 开箱即用 |
| **一键回滚** | 无 | 后端 `REME_STENO_V3=0` 一键切回旧检索路径，零数据迁移 |

---

## 2. 安装与空间设置

在 DSH 安装包含 Python wheel 的多空间发布包。默认创建独立的 `default` 空间，不必手动引导、选端口或写 `router.cjs`。先前发布的单库包不含本功能。

新装时下载[发布包](https://github.com/YueNing0327/dsh-yn-steno/releases/download/v3.3.0/yuening0327-dsh-steno-plugin-3.3.0.tgz)，对照 [SHA256SUMS.txt](https://github.com/YueNing0327/dsh-yn-steno/releases/download/v3.3.0/SHA256SUMS.txt) 核对后，在下载目录执行下方命令。升级现有多库前先备份并查看[外接和回滚说明](docs/spaces-migration.md)。

```sh
dsh plugin --profile desktop add ./yuening0327-dsh-steno-plugin-3.3.0.tgz
```

先在 DSH 打开工作区，再从「插件」进入 Steno 的组件配置。在「工作区独立记忆」中按路径确认工作区，打开对应开关。工作区改名请在 DSH 中操作。开关只改变新会话归属，关闭后原库和队列保留，重开继续。侧栏「Steno」会分开显示本会话使用的库和正在只读浏览的库。

展开「自动记忆与梦境」可按库开关自动记忆、查看待处理轮数和梦境状态。托管自动记忆优先使用显式配置的对话模型，否则仅复用可核实为原会话同一账号和模型的 DeepSeek Account。没有可用模型时，手动记忆正常，自动记忆留在本地待发；梦境不借用会话账号。模型与队列的隐私边界请见[空间配置与数据布局](docs/spaces.md)。

## 3. 配置说明

默认配置是 `{}`。详见[双空间 JSON 与字段表](docs/spaces.md)、[五区外接示例](docs/spaces-migration.example.json)及[迁移和回滚工具](docs/spaces-migration.md)。旧单库连接项仅映射到默认空间。

| 配置键 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `endpoint` | `STENO_ENDPOINT` | `自动分配` | Steno 本地 HTTP 服务地址（不允许内嵌凭据、查询参数或片段）。 |
| `authToken` | `STENO_API_TOKEN` | `""` | 旧网关的可选 Bearer 令牌。 |
| `tokenFile` | `STENO_TOKEN_FILE` | `""` | 可选令牌文件绝对路径。 |
| `tokenHeader` | `STENO_TOKEN_HEADER` | `X-ReMe-API-Token` | 携带实例令牌的 HTTP 请求头名称。 |
| `language` | `STENO_LANGUAGE` | `zh` | 宿主语言；工具指引固定中英双语。 |
| `searchLimit` | `STENO_SEARCH_LIMIT` | `18` | `steno_search` 默认返回条数（1–50）。 |
| `maxQueries` | `STENO_MAX_QUERIES` | `3` | 主问与补查合计上限（1–3）。 |
| `hotEnabled` | `STENO_HOT_ENABLED` | `true` | 是否启用热层系统提示注入（`order: 10300`）。 |
| `hotDir` | `STENO_HOT_DIR` | 自动发现 | 存放 `rules.json`、`persona.json`、`public.json` 的目录。 |
| `enableWriteTools` | `STENO_ENABLE_WRITE_TOOLS` | `true` | 是否注册 `steno_write`（严格原子只新建）。 |
| `enableHotTool` | `STENO_ENABLE_HOT_TOOL` | `true` | 是否注册 `steno_hot`。 |
| `enableMemoryPanel` | `STENO_ENABLE_MEMORY_PANEL` | `true` | 是否同时挂载合并版只读多空间侧栏网关（`remePanel/*`）。 |
| `enableLegacyRemeAlias` | `STENO_ENABLE_LEGACY_REME_ALIAS` | `false` | 将六项工具切换为旧前缀，绝不同时注册两套。 |
| `rootAgentsOnly` | `STENO_ROOT_AGENTS_ONLY` | `true` | 设为 `true` 时禁止子 Agent 调用记忆工具。 |

---

## 4. 6 个 `steno_*` 工具参考

| 工具名 | 职责定位 | 读写权限 | 后端接口 | 核心特性 |
| --- | --- | --- | --- | --- |
| `steno_search` | 长期记忆语义召回 | 只读 | `/search` | 支持主查询 `query`（固定保留为 `q_0`）与可选 `queries[]` 多路并发补查；合并去重并保留来源，每次请求只返回 1 份不超过 **4,500 Token** 的记忆包。 |
| `steno_find` | 摘要/笔记字面关键词定位 | 只读 | `/list` + `/load` | 逐文件字面子串匹配并返回 `[path:Lline]` 上下文片段；**绝不**调用 `/search` 或记忆装箱。 |
| `steno_list` | 列出工作区记忆文件 | 只读 | `/list` | 支持相对目录前缀与 `limit`（1–500），截断时明确提示。 |
| `steno_load` | 按路径读取完整记忆正文 | 只读 | `/load` | 严格路径穿越校验；受宿主 `loadMaxChars` 限制（最高 524,288 字符）。 |
| `steno_write` | 仅新建 `.md` 笔记，默认仅索引 `daily/` 和 `digest/`，请查看回执的 `indexed` 字段。 | 仅新建 | `/write_create_only` | 服务端 OS 原子 `O_CREAT\|O_EXCL`（同名返回 `409`，绝不覆盖）；支持以上两种写法，支持修正链元数据（`supersedes_ids`、`event_type`、`date_clue_text`、`status`）。 |
| `steno_hot` | 查看当前生效热层快照 | 只读 | 本地磁盘（`hotDir`） | 只读展示当前加载的 `persona`、`rules`、`public` 热层内容；可传 `query` 过滤，不写盘。 |

> **旧调用兼容**：如需兼容历史工作流中的 `reme_search`，可在配置中开启 `enableLegacyRemeAlias: true`（或设置 `STENO_ENABLE_LEGACY_REME_ALIAS=1`）。六工具统一切换前缀；先停用旧插件，遇同名注册拒绝加载。配置显式值优先于环境变量。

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

## 6. 权限、隐私与数据目录

各空间独立使用记忆、索引、热层、令牌、自动记忆队列和任务状态。首次准备环境可能下载运行依赖和模型；配置远端向量或对话模型会把相应文本交给该提供者。面板只读，设置页通过宿主保存配置。详见[执行与数据边界](docs/spaces.md#执行与数据边界)。

## 7. 升级与回退

先保留旧配置、启动器和离线数据副本，停用旧采集并核实原队列。不要让两套后端共写同一目录。卸载只停止托管进程，不删除笔记或模型。回退前核对新增数据，按[迁移说明](docs/spaces-migration.md)恢复原配置。
