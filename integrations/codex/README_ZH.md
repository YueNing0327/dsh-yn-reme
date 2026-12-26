# 在 Codex 中使用 Steno

[English](./README.md)

Steno 绑定宿主的实际工作目录，连接已运行的本地服务。不启动后端，不另开整理定时器，
也不在 Stop 时自动上传对话。切换前排空旧插件队列、停用旧入口，避免重复采集。

## 安装候选版

宿主需要 Node.js 22.17+。从仓库根目录执行下列命令，把路径替换为可信目录下**尚不存在的绝对路径**。
脚本将唯一的内核源码、技能、Hook 和服务入口打入独立市场。只安装生成的市场，不直接安装仓库或插件源目录。
Codex 会缓存 Hook 和技能，但生成的 MCP 入口仍指向构建目录；请保留该目录，升级另建目录、重新安装。

```sh
node integrations/codex/build.mjs /absolute/path/steno-market
codex plugin marketplace add /absolute/path/steno-market
codex plugin add steno@steno-codex
```

打开项目后，在宿主里审核两个 Hook。仅经验证的主会话在启动、恢复、压缩、清空时注入已发布热层；
每 12 轮后刷新。仅保存绑定指纹、轮次编号和计数，不信任事件里的原话文件路径。

## 绑定工作区

另行启动兼容 Steno 3.1.1 的后端。在 `$CODEX_HOME/steno/registry.json`（默认 `~/.codex/steno/registry.json`）
设置可信绑定，也可让 MCP 与 Hook **同时**用 `STENO_REGISTRY` 指向同一个绝对路径。

```json
{
  "spaces": [{
    "id": "research",
    "workspaceDirs": ["/absolute/projects/research"],
    "managed": false,
    "endpoint": "http://127.0.0.1:17501",
    "dataDir": "/absolute/data/research",
    "tokenFile": "/absolute/data/research/control/instance-token",
    "hotDir": "/absolute/data/research/hot"
  }]
}
```

`dataDir` 是含 `memory/` 和 `control/` 的实际数据根。各库凭据独立，仅填写令牌文件路径。
注册表、凭据、发布模块及其目录应由操作者保管，模型无写权限。工作区按目录最长匹配，
未绑定、坏配置、断线或凭据变化都不会改用其他库。修改注册表后重新连接，勿将 MCP 的 cwd 设为插件目录。
默认不配 `sharedReadSpaces`；显式配置后仅向四个笔记读工具授权指定的库。

## 验证与使用

- `steno_status` 核对 scope 和健康。`steno_search` 在 query 里保留原始核心问题，queries 可放 1–2 条中性补查。
  用 `steno_list`、`steno_find`、`steno_load` 核对原文。已发布的偏好用 `steno_hot` 单查，不混入后端命中。
- `steno_write` 传 title、summary，或 path、name、description、content。更正用新文件并传
  `metadata.supersedes_ids`。读回核验不等于检索命中。
- `codex_sessions`、`codex_transcript` 只读本目录主会话。`steno_preview` 本地核对起止行（含首尾）、
  完整问答、凭证和上海自然日。外发默认关闭。仅对获准空间配置 `codex.spaces.research.allowExternalSave=true`。
  用户须明确授权选段、目标与外部 DeepSeek 处理，宿主保持操作确认；同一连接以相同范围和指纹加
  `authorize_external: true` 调用 `steno_save`。指纹和参数都不是授权凭证。先在服务侧核实模型去向。
  每条消息在提交前登记；回执未知先核查 `control/`，不要重发。
- `steno_set_rule` 须在 `codex.spaces.research.hotPublisher` 显式配置 `originalDir`、`baseline`
  （原 persona、rules 的 SHA-256 数组，依此顺序）、`mapFile`、`budgetModule`（可信本地 ESM，
  导出 `packPools`）和 `budgetSHA256`。此时 `hotDir` 指向 `content/pools`。发布前核原始池、
  `content/public.json`、已发布双哈希、关联和预算，发布后读回。仅可用 id 和 previous 更新追加规则。
  该池的所有获准读者都会看到修改，不放私密内容。
- 临时迁移可设 `STENO_ENABLE_LEGACY_REME_ALIAS=1` 后重新连接，替换前缀，不同时暴露两套工具；
  两个宿主原话工具不改名。

在 `integrations/codex` 执行 `npm test`。旧 Python 目录仅供兼容回归，旧安装器、截图及自动采集说明不适用于本插件。
