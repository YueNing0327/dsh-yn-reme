# @local/dsh-memory-panel 0.2.0

DSH 桌面左侧栏「记忆」面板。源码目录：`F:/肥鱼专用/work/reme-memory-panel-20261210`（git 管理）。0.2.0 由 Claude（反重力）2026-12-20 编写，按用户决定统一放在肥鱼专区。

## 0.2.0 改了什么

- **能看了**：reme-spaces 1.0.0 把原面板的数据通道换成了一律拒绝的桩（侧栏没有会话身份）。
  新增本地插件 `reme-panel-spaces`（源码 `host/reme-panel-spaces.mjs`），注册只读 RPC
  `remePanel/*`。面板顶部选专区，网关按 `F:/肥龙专用/work/reme-spaces/router.cjs`
  找到该专区自己的端口（3461–3465）和凭据，只转发 list / load / search / health_check / status。
  不写库、不跑 auto_memory / auto_dream、不注册给 agent 的工具。
- **热层**：新「热层」页读取已发布的共享池
  `F:/肥龙专用/work/pools-generic-20261211/content/{pools/persona.json,pools/rules.json,public.json,release.json}`，
  显示人物画像、软规矩、公共记忆，关联图里点节点高亮相关项；公共记忆的整理依据若在当前专区存在，可点开原笔记。
- **笔记关联**：解析笔记里的 `[[...]]` 引用，笔记详情新增「关联」视图：关联图、出链、反链（带引用行号）、
  热层引用、同标签笔记、来源会话（session/dialog）、未找到的链接。列表和概览显示关联数与「关联最多的笔记」。
- **状态**：改为显示所选专区服务的健康与组件明细（原 runtime / 立即整理依赖被桩掉的通道，已移除）。

## 安装 / 回滚

    powershell -ExecutionPolicy Bypass -File scripts/install-0.2.ps1
    powershell -ExecutionPolicy Bypass -File scripts/rollback-0.2.ps1 -Stamp <备份时间戳>

安装前把 profile 的 `cordis.patch.yml`、`package.json`、现有面板目录备份到 `backup/<时间戳>/`。装完重启桌面端。

## 验证

    node --check lib/client.js
    node test/gateway-spaces.live.mjs      # 五个专区 list/load/health + 热层 + 越权拒绝（只读）
    node test/render.live.mjs claude       # 面板 store → 网关 → 真实服务，全部标签页服务端渲染到 _tmp/render
