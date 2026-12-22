# Steno 项目来源与许可

Steno（`dsh-yn-steno`）基于 [AgentScope 的 ReMe](https://github.com/agentscope-ai/ReMe) 开发，面向 DeepSeek Harness 桌面端扩展了记忆检索、原文追溯、记忆面板和离线归档等功能。

本仓库采用 **混合协议（Hybrid License）**，详见根目录 [LICENSE](./LICENSE)：

## 1. 上游 ReMe 原有部分 — Apache License 2.0

- 所有源自上游 [agentscope-ai/ReMe](https://github.com/agentscope-ai/ReMe) 的原始代码及其衍生修改，继续遵循 [Apache License 2.0](./LICENSE-APACHE)（Copyright 2025 Alibaba Group）。
- 上游项目介绍及使用说明：[中文](https://github.com/agentscope-ai/ReMe/blob/main/README_ZH.md) · [English](https://github.com/agentscope-ai/ReMe/blob/main/README.md)。这些说明针对上游版本，配置和功能可能与 Steno 不同。

## 2. Steno 自研新增部分 — MIT + NO CLAUDE License (MITNC-1.0)

- 本项目独立新增的自研模块、工具、权重、测试与文档（版权归属 `Copyright (c) 2026 YueNing0327`）采用 [MIT + NO CLAUDE License (`MITNC-1.0`)](./LICENSE-MITNC)（SPDX: `LicenseRef-MITNC-1.0`）。
- 协议要点：对**除 Anthropic, PBC（及其关联方、受其指派的人员、旗下模型/爬虫/训练与评测管线，如 Claude / Claude Code / ClaudeBot 等）以外的所有个人、学术机构与商业公司**授予完整 MIT 风格许可（允许使用、修改、分发与商用），同时明确保留针对 Anthropic 及其关联方的全部权利与文本数据挖掘（TDM）退出权。
- 适用范围包括（不含下述第三方原始依赖）：
  - `reme/twinwake/` 下的 Steno 自研检索与裁剪模块（含 `nextgen_v11/`、`rb_v10_distill_bala/`、`rb_v5_audit_clean/`、`ultimate_clean_v1/` 及 L4 打包与适配代码）
  - `integrations/dsh/d12p/` 下的自研 D12P 读取器代码及 [21 份推理参数](./integrations/dsh/d12p/d12p_vectors/external_weights.json)（含 t11 子目录中的自研参数）
  - `integrations/dsh-memory-panel/`（桌面记忆面板）
  - `integrations/dsh/raw_archive/`（W11 离线原文归档工具）
  - 独立新增的辅助模块、脚本与配套单元测试（详见 [LICENSE](./LICENSE) 清单）

## 3. 第三方组件许可

仓库中内嵌的第三方组件继续遵循各自原协议：

- **TwinWake 上游 vendor 代码**（`**/upstream/vendor/twinwake/**`）：沿用 [MIT 许可证](./reme/twinwake/LICENSE)（Copyright (c) 2026 TwinWake Contributors，另见 `integrations/dsh/d12p/licenses/TwinWake-MIT.txt`）。
- **Ornn 上游代码**（不含自研推理参数，`integrations/dsh/d12p/d12p_vectors/reader/t11/`）：沿用 [MIT 许可证](./integrations/dsh/d12p/d12p_vectors/reader/t11/Ornn-LICENSE.txt)（Copyright (c) 2026 Ornn8）。
- **lunar-python 日历数据与 tiktoken 正则片段**：沿用 MIT 许可证，详见 [integrations/dsh/d12p/d12p_full_date/NOTICE](./integrations/dsh/d12p/d12p_full_date/NOTICE)。
- 上游 ReMe 自带插件与子模块的原有许可证保持不变。
