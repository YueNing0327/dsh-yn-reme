# Steno 独立记忆空间（桌面插件）

## 安装与新增

安装含 `vendor/wheels/reme_ai-*.whl` 的插件包即可。需要 Node.js 20+、可用的 Python 3.11+（含 venv/pip），首次建立运行环境时需要可访问依赖源与本地模型缓存或下载源。**不用**先开服务、选端口或写路由。不要同时运行旧单库启动脚本和新托管实例。

空选项 `{}` 或 `{"spaces":[]}` 自动建立 `default`，未开启独立记忆的工作区共用它。宿主设置服务 `stenoWorkspaces` 按真实目录而非标题识别工作区；同名可以共存，改名不换库。首次开启新建空库，不复制默认库。关闭只让**新会话**改用默认库，并暂停原库自动投递；旧会话仍用原库，自动记忆开启时仍可在原队列积压。重新开启继续用原笔记、索引、令牌和队列。独立开关与自动记忆开关互不覆盖；删除宿主登记也不删除数据。

`overview` 给出工作区、每个库的状态和本会话实际归属，`activeSession` 可单独查询。切换工作区前先用 `validateWorkspace` 预检，再用 `setIndependent` 提交；每库自动记忆使用 `setAutoMemory`。两种修改都使用点击时对应的 `revision`；若其他窗口已保存，先刷新确认再操作。只读面板 `remePanel` 只切换浏览目标。现在的设置卡不再编辑整张空间表，原有手工 `spaces` 配置仍兼容，不能把删除一行配置当成关闭开关。全外接且无默认库的布局不能自动改用默认库；旧配置一库多个根目录共用一个队列，不能只暂停其中一个根。

下面是两空间等价配置。示例中的 `~/projects/alpha`、`~/projects/beta` 需替换为现有目录。顶层工具、查询和超时选项对所有空间生效；旧单库连接与热层选项仅对默认空间生效。

```json
{
  "requestTimeoutMs": 90000,
  "rootAgentsOnly": true,
  "spaces": [
    {
      "id": "default", "name": "主空间", "workspaceDirs": ["~/projects/alpha"],
      "autoMemoryEnabled": true, "autoMemoryInterval": 5,
      "autoDreamEnabled": false, "dreamCron": "0 23 * * *", "sharedReadSpaces": []
    },
    {
      "id": "project-b", "name": "项目空间 B", "workspaceDirs": ["~/projects/beta"],
      "autoMemoryEnabled": false, "autoMemoryInterval": 2, "autoMemoryRetryMs": 1000,
      "autoDreamEnabled": true, "dreamCron": "0 2 * * *", "sharedReadSpaces": []
    }
  ]
}
```

| 字段 | 默认与语义 |
| --- | --- |
| `id`、`name` | ID 为 1–64 位字母、数字、连字符、下划线，字母开头，排除系统保留名；ID 和显示名均不区分大小写去重。显示名省略时取 ID，默认空间显示「默认空间」。 |
| `workspaceDirs` | 默认空列表。仅信宿主当前登记的同一会话对象及其不可变 `header.cwd`，不读工具参数、消息或代理自报路径。独立登记的嵌套工作区有自己的开关；普通子目录按目录边界选最长真实路径；拒绝重复绑定、重定向、失效路径。未绑定目录才可用默认空间。全外接且没有 default 时不额外建库，未绑定即拒绝。 |
| `autoMemoryEnabled` | 新空间默认开。按会话采集正常完整轮次中的用户与助手文本，不取工具输出、推理或插件注入。关闭停止采集、投递与重试，既有待发保留。旧外接单库缺省关。 |
| `autoMemoryInterval`、`autoMemoryRetryMs` | 每会话每 5 个有效轮次投递一次，范围 1–1000。每轮先持久化；跨日或重启恢复时可提前结批。临时失败按原批次 ID 指数重试，起始 1000 毫秒，最高 60000 毫秒。 |
| `autoDreamEnabled`、`dreamCron` | 默认关，五段 cron，默认 `0 23 * * *`，按后端时区静默整理。托管时变更计划会重启相应实例；外接时由原服务管理。 |
| `sharedReadSpaces` | 默认空。A 中填写 B 的 ID 后，仅 A 的检索、找字、列目录和加载工具可显式传 `readSpace: "B"`，不做跨库合并、自动补查或反向授权。先核验 A 的服务；写入、自动记忆、热层和梦境不接受该授权。 |
| `hotDir`、`sharedHotDir` | 默认独立；需共享时，参与者都要显式设 `sharedHotDir:true` 并指定同一外部目录，不得指向其他空间的数据树。热层故障不注入旧库快照。 |
| `managed`、`dataDir`、`endpoint`、`tokenFile` | 默认托管，路径与端口自动分配。高级路径需绝对路径，服务地址限定 `http://127.0.0.1:<port>`。外接设 `managed:false`，填服务地址和独立的令牌文件路径，不填令牌值。数据根、端口与凭据不能复用。 |

## 执行与数据边界

- 采集时无法绑定原模型的轮次，以及原始请求累计两次被 HTTP 400、413、415 或 422 拒绝的批次，会隔离到原库 `queue/dead-原因-批次ID.json`。文件保留私有原文供本机核查，不自动清除、重投、改道或记作签收。`overview` 的 `quarantinedCount` 单列可读隔离轮数，不计入 `pendingCount`；隔离文件损坏时保留文件并记日志。已绑定但原会话暂不可用、鉴权或网络故障仍按原顺序等待恢复。
- 默认根目录是 `~/.steno`，可用 `workspaceDir` 或 `STENO_WORKSPACE_DIR` 指定独立根。DSH 保存用户设置；插件原子维护 `control/spaces.json`，保存端口、路径及绑定元数据，不保存令牌。工作区开关及自动记忆覆盖项存于 `control/workspaces.json`，会话首次绑定写入 `control/sessions/` 的散列文件名（不含对话、原始会话 ID 或凭据）。重启时用相同设置和同一根。移除项不删任何数据，状态记录本身不授予访问权。
- 各空间默认位于 `spaces/<id>/`。其中 `memory/daily/`、`memory/digest/` 是可读写笔记；`memory/metadata/` 等为后端索引与任务状态；`hot/{rules,persona,public}.json` 为本区热层；`queue/` 为私有自动记忆队列；`control/instance-token` 为 32 随机字节的十六进制，HTTP 使用 `X-ReMe-API-Token`。保护数据根及队列的本机访问权限。不要把令牌放到记忆目录、设置或日志。
- 托管进程共享根下的 `.venv` 与只读模型缓存（默认 `~/.cache/steno/models`）。可用 `STENO_PYTHON` 复用已安装正确 wheel 的解释器，`STENO_MODEL_CACHE_DIR` 指定缓存。每个空间单独占用运行内存。旧手工引导的环境不被后台强制升级。新包发版前要核对内置 wheel 内容，而非只看 Python 版本号。
- 首装下载 Python 依赖与本地向量模型，不提供模型账号。显式 Steno 对话模型配置优先，例如 `LLM_BASE_URL`、`LLM_MODEL_NAME` 和服务要求的 `LLM_API_KEY`。否则托管自动摘要仅在宿主可验证原会话的 DeepSeek Account、部署和模型均一致时通过宿主调用，不导出密钥，不借默认模型，不把用户会话日志附给调用。外部模型会收到摘要所需的消息和工具上下文，可能发生计费。宿主模型不供无会话的梦境使用。无模型时手动读写和检索仍可用，自动记忆保留在本库；关闭自动记忆可停止新采集和投递。没有原授权证明时不推测账号；宿主绑定批次只有在能重新核实原活会话时才可重投。旧写入器不支持宿主绑定的 v2 批次，降级前先排空。
- 主会话以外默认禁用；显式 `rootAgentsOnly:false` 仍需宿主登记及同样的目录判定。侧栏是本机用户显式选库的只读入口，不是代理工具权限。它只能调用 `list/load/search/health_check/status`，读取当前空间已发布热层，不写库或触发任务。
- 空间不可达、鉴权失败、配置无效或热层损坏时不改道。无效行单独隔离，其他合法空间继续服务。热更新仅把工作目录误填为不存在的路径时，原库和原绑定仍通过校验才继续服务；坏目录单列报错，重启不凭历史记录恢复权限。修正后重新保存。看 DSH 日志、根目录 `steno-bootstrap.log`、各区 `control/backend.log` 和面板诊断。不要靠修改令牌或抢占端口恢复服务。换端口、路径、令牌前先用原配置排空队列；队列归属不匹配时会拒绝重放。
- 旧单库显式 `endpoint` 继续作为外接默认库；`autoStartBackend:true` 可保留旧托管布局。旧 `hotDir`、`tokenFile`、Bearer `authToken` 沿用，旧根目录能直接列文件，因此其他自动分配的空间放在旁边的独立目录。旧独立面板可以继续使用路由文件，统一插件不再执行它。迁移多库请看[五区示例](spaces-migration.example.json)和[复制、迁移与回滚](spaces-migration.md)。
