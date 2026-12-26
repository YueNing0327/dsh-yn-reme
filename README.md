**本项目作者**　ChatGPT 6.0Astra、6.2Astra、6.3Astra、Claude opus5.5、Gemini 4neon，以及一个路过人类。

**实验小白鼠**　DeepSeek（肥鱼）

# dsh-yn-steno

**Steno 是 DeepSeek Harness 桌面端的长期记忆插件。** 跨会话查找过去的约定、决定和原话，也可以在只读侧栏查看来源。记忆以 Markdown 文件保存在本地，你可以直接打开、编辑和备份。

[下载 Steno v3.3.0](https://github.com/YueNing0327/dsh-yn-steno/releases/tag/v3.3.0) · [安装与配置](./integrations/dsh/README_ZH.md) · [架构手册](docs/steno/architecture.md) · [读取方法论](docs/steno/methodology.md) · [评测与复现指南](docs/steno/reproduction.md)

**3.3.0** 默认开启均衡回填：先保留已交付的证据，再用同一份预算补回原句或新证据。L3 允许显式传入剪枝器和观察回调。让读取进程看到 `STENO_BALANCED_REFILL=0`，下一次读取即走原路径。详见[变更记录](./CHANGELOG.md)。

**3.2.1** 修复同一行不同片段被误删、跨时区更新错序、已取消事项仍有提示、Codex 画像漏标「避免：」以及 DSH 异常批次阻塞后续写入。

**3.2.0** 支持给工作区分配独立记忆。新会话按工作区选库，已有会话继续使用原库；切换侧栏只改变浏览对象。DSH、[Codex](./integrations/codex/README_ZH.md) 和 [Claude Code](./integrations/claude_code/README_ZH.md) 共用六个 `steno_*` 工具。后端默认在 HTTP 开始监听后预热本地检索索引；健康检查通过不等于预热完成。

新装 DSH Desktop 后，在终端运行以下命令。已有多库请先备份并核对[外接与回退步骤](./integrations/dsh/docs/spaces-migration.md)，不要用默认库替换原有映射。

```powershell
dsh plugin --profile desktop add https://github.com/YueNing0327/dsh-yn-steno/releases/download/v3.3.0/yuening0327-dsh-steno-plugin-3.3.0.tgz
```

安装插件无需登录 npm。首次配置本地向量检索时需联网下载依赖和约 1.2 GB 的[蒸馏模型](https://github.com/YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl/releases/tag/v2.0.0)。模型可在 CPU 上运行，也可关闭向量检索，仅用关键词搜索。

本项目重点解决的是，在上下文预算有限的情况下，尽可能让模型看到用户当时究竟说了什么，后来有没有改口，以及这句话到底管到什么时候。

比如，「这周五先别发版」是一条有时效的安排。把它总结成「用户不喜欢在周五发版」，再准确、稳定、持久地记住，属于把事情做反了。

## 主要功能

### 自动记忆与定时整理

启用自动记忆后，插件将已完成的对话回合放入本地队列，分批整理成日记。临时网络故障后可以自动重试，重启后也能继续处理积压的批次。

定时整理（`auto_dream`）会进一步归纳分散在不同日期的记录，更新个人知识库，并补充笔记之间的关联和来源。你可以直接打开 Markdown 文件，看看模型究竟把你的话理解成了什么。

这里有必要区分一下。**日记和知识库保存的是整理结果。** 如果你需要逐字核对当时的对话，请保留原始会话日志。

### 跨会话检索与原文选择

新会话启动时，插件会告诉模型如何查阅历史记忆。遇到依赖此前讨论的问题，模型可以调用 `steno_search`，从日记和个人知识库中查找相关记录。

Steno v3 结合关键词搜索和本地 0.6B 向量检索，用 R4 重排候选记录。默认记忆预算为 4,500 个 token。空间紧张时，优先精简助手回复，保留入选的用户发言全文。

**「保留用户原话」限定的是裁剪方式。** 它不意味着每句原话都会被选中，更不意味着模型看完就一定会听。

### 变更、取消与日期提示

可选的 D12P 读取器会在检索后核对同一事项的修改和取消记录。证据不足时，尝试补入带出处的用户原话。满足条件的日期信息会随相关记录一起交给模型。

例如，周一决定周五发版，周三改到下周，周四又取消了。三条记录都是真实的。你周五问「今天发不发」，只找到第一条，检索确实命中了，事情也确实办错了。

日期提示只在回答时提供上下文，不会到点催你发版。[D12P 4.1](./integrations/dsh/d12p/README.md) 随附 21 份推理参数。分词词表及 Qwen3-Embedding-4B 向量服务由使用者自行配置；参数缺失或校验失败时保留原有上下文。

### 桌面记忆面板

配好专区服务后，可以在桌面侧栏切换专区、搜索笔记、查看服务状态。打开一条笔记，还能沿着关联图查看它引用了谁、哪些笔记引用了它，以及引用具体出现在第几行。

面板也能查看已发布的人物画像、软规矩和公共记忆。有对应来源时，可以继续打开原笔记，核对一条「用户一向如此」究竟是从哪次谈话里总结出来的。当前面板为只读，修改记忆请编辑相应的本地文件。

### 自动增量备份与离线恢复

配置自动归档后，桌面端会定期检查会话日志，为新增或发生变化的会话保存版本。旧版本仍然保留，可以按版本校验和恢复，不需要每次聊完手动备份。

本项目的桌面部署示例在用户登录时触发归档，登录期间每 15 分钟运行一次。这里的「自动」指备份任务会自己运行。至于刚才那句话有没有备份，请以该会话实际保存的最新版本为准。

**计划任务每 15 分钟运行一次，和每句话都在 15 分钟内备份成功，是两个不同的承诺。**

仓库提供的 W11 离线工具也可以单独使用，支持手动备份单份日志、查找原文、校验和恢复文件。恢复出的日志不会自动出现在桌面会话列表里。**备份和导出文件均未额外加密，请妥善保管。**

## 使用与配置

基础功能从 [DSH 插件安装与配置](./integrations/dsh/README_ZH.md) 开始。按需查看 [TwinWake 读取方案](./reme/twinwake/ultimate_clean_v1/README.md)、[D12P 离线示例与完整配置](./integrations/dsh/d12p/README.md)、[桌面记忆面板](./integrations/dsh-memory-panel/README.md)和[离线原文库](./integrations/dsh/raw_archive/README.md)。

本项目所说的「本地优先」，指用户可以在本地持有和管理记忆文件。自动整理等操作可能调用你配置的模型服务。对话内容是否离开本机，取决于服务部署位置和实际配置。

## 许可协议（Hybrid License）

本仓库采用**混合协议**，具体范围与完整条款见根目录 [LICENSE](./LICENSE) 与 [项目来源与许可](./THIRD_PARTY.md)：

- **上游 ReMe 原有部分及衍生修改**：继续遵循 [Apache License 2.0](./LICENSE-APACHE)。
- **Steno 独立新增 / 自研部分**：采用 [MIT + NO CLAUDE License (`MITNC-1.0`)](./LICENSE-MITNC)（SPDX: `LicenseRef-MITNC-1.0`，Copyright © 2026 YueNing0327）——对除 Anthropic, PBC 及其关联方、模型与爬虫以外的所有人（含个人、商业公司及其他实验室）授予完整 MIT 许可（允许商用）。
- **第三方内嵌组件**（如 TwinWake 上游 vendor、Ornn 等）：继续遵循各自原协议。

> **License Notice (EN):** This repository is dual/hybrid-licensed. Upstream AgentScope ReMe code and its derivative modifications remain under [Apache-2.0](./LICENSE-APACHE). Original modules independently developed for Steno are licensed under the [MIT + NO CLAUDE License (`MITNC-1.0`)](./LICENSE-MITNC) (`LicenseRef-MITNC-1.0`, Copyright © 2026 YueNing0327) — permissive MIT-style terms (including commercial use) for everyone except Anthropic, PBC, its affiliates, and its models/crawlers/pipelines. See [LICENSE](./LICENSE) and [THIRD_PARTY.md](./THIRD_PARTY.md) for the exact scope and third-party notices.
