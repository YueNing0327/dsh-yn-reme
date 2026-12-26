# 在 Claude Code 中使用 Steno

[English](./README.md)

插件通过共用的 Node stdio 桥，仅暴露六项核心工具，不透传全部服务端任务。它不读 Codex 会话，
不启动后端或定时器，不自动采集对话。

另行启动兼容 Steno 3.1.1 的本地后端。按[工作区示例](../codex/README_ZH.md#绑定工作区)
配置由操作者保管的 JSON 注册表，令 `STENO_REGISTRY` 指向其绝对路径。
从正确的工作区启动宿主。按宿主真实 cwd 绑定；未绑定或故障时报错，不换库。

宿主需要 Node.js 22.17+。从仓库根目录构建到尚不存在的绝对路径：

```sh
node integrations/claude_code/build.mjs /absolute/path/steno-market
```

在 Claude Code 中安装生成目录，不直接安装仓库：

```text
/plugin marketplace add /absolute/path/steno-market
/plugin install steno@steno-marketplace
```

切换前排空旧队列、停用旧采集器。代码或配置更新后重新构建并连接。
`steno_search` 保留用户原始核心问题，必要时中性补查。用 `steno_list`、`steno_find`、`steno_load`
核对原文。`steno_hot` 查已发布的热层。`steno_write` 仅新增，更正用 `metadata.supersedes_ids` 关联旧记录。
`STENO_ENABLE_LEGACY_REME_ALIAS=1` 临时替换前缀，不同时暴露两套工具。

在 `integrations/codex` 执行 `npm test` 可测两端打包后的 stdio。此处只作隔离协议验证，
不是 Claude Code 本机宿主联调。旧 Python 实现保留兼容回归，不进入 Steno 安装包。
