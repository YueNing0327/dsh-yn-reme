# D12P 第四版 · 带日期提示的桌面读取器

这个可选模块在宿主检索后处理一份已授权的记忆上下文。它核对同一件事的修改和取消记录，检查证据是否充足，必要时补入带出处的用户原话。符合日期条件的事项才会显示在回答上下文中。模块本身不推送提醒、不写入历史，也不代替宿主生成最终回答。

**开箱试用**只需要 Python 3.11 或更高版本。公开源码包含事务关联、日期候选、读取器、向量接口和宿主适配。完整研究配置还需要 21 份单独授权的参数文件、分词词表和本地嵌入服务。这些文件和服务由安装者提供。未装参数时，读取器保留传入的原始上下文，返回 `weights_unavailable`。

This optional desktop reader traces updates to their original messages and can show verified date cues. The offline demo uses fictional records. The public source includes a checked fallback and separate import tools for authorized weights. It contains no model checkpoints, conversations, or embedding caches. See the [reader API](d12p_full_date/README.md) and [local model setup](d12p_vectors/README.md).

## 本地试用

在本目录运行以下命令，无需模型、网络或账号。

```console
python -B -S -X utf8 demo.py
python -I -S -B -X utf8 verify.py
```

示例中的摄影课从周三改到周五，第 2 条记录会指回第 1 条。第 3 条是归还折叠椅的提醒，只在约定当天成为日期候选。提前一天、已展示或撤回的情况下，候选为空。输出最后的 `reader` 段说明完整读取器实际走了哪条路径。日期候选和最终展示分开统计。

`verify.py` 检查 [公开文件清单](PUBLIC.json)，复制清单中的文件到临时目录，并在禁用联网、没有研究权重的情况下运行合成测试。此命令可直接用作 CI 检查。标准库模式会跳过需要 PyYAML 或分词词表的测试。设置好可信词表并安装推理依赖后，可另运行 `python -I -B -X utf8 verify.py --with-tokenizer` 执行全部检查。

## 安装到隔离环境

先进入本分支的 `integrations/dsh/d12p` 目录，在准备使用的独立 Python 环境中运行以下命令。导出目录必须不存在。请在安装权重前完成打包。

```console
python -I -S -B -X utf8 verify.py --export ../../../../d12p-public
python -m pip install "../../../../d12p-public[inference]"
```

安装命令可能需要访问软件源获取构建工具和运行库。已有 setuptools 77 或更高版本的离线环境也可运行以下命令构建纯 Python wheel。

```console
python -m pip wheel --no-index --no-build-isolation --no-deps --wheel-dir ../../../../wheels ../../../../d12p-public
```

### 显式加载本地资源

1. 在源码目录以外，切换到刚才安装的 Python 环境。已有本地授权参数时，将下面命令中的 `SOURCE` 替换为含 `core`、`t06`、`t11` 的参数目录。导入器先检查 [21 个文件的相对路径、长度和 SHA-256](d12p_vectors/external_weights.json)，不覆盖冲突文件。校验值用于标识参数，不授予使用或再分发许可。
2. 将 `D12P_CL100K_PATH` 指向已有的 `cl100k_base` 词表，或用 `TIKTOKEN_CACHE_DIR` 指定可信缓存目录。读取器只接受校验一致的词表。
3. 如需语义检索，为每个授权域配置独立的本地向量适配器。默认适配器连接回环地址上的 Qwen3-Embedding-4B 服务，要求返回 1,024 维归一化向量。使用前核对本地服务及其日志策略。详见[服务接口与分段规则](d12p_vectors/README.md)。

```console
python -m d12p_vectors.weights install SOURCE
python -m d12p_vectors.weights verify
```

没有授权参数时可一直使用离线示例，或只使用[事务关联](d12p_links/README.md)等不依赖权重的模块。完整读取路径需要外部资源就绪。已安装参数的环境和运行时缓存应始终留在本地。

## 启动与回退

桌面服务应从本分支加载 ReMe。先在服务进程设置 `REME_TWINWAKE=1`，使用宿主原有的鉴权、目录和模型配置构造应用。把下列代码放在实际处理搜索的服务进程内。此处 `app` 是宿主创建的应用，`domain` 是已核实的授权域，`authorize` 是宿主提供的实时授权回调。回调须根据当前身份返回允许的会话与消息 ID，拒绝时返回空映射。

```python
from pathlib import Path
from d12p_desktop import install

reader = install(
    app,
    domain=domain,
    memory_root=Path(app.context.app_config.workspace_dir).resolve(),
    authorize=authorize,
)
try:
    app.run_app()
finally:
    reader.close()
```

使用宿主原有的 `search` 调用。若服务由独立守护进程启动，需要在实际创建应用的进程中注册。单独执行 `reme start` 不会自动加载这个可选扩展。

- [桌面接入](d12p_desktop/README.md)说明如何将适配器挂到本分支的 ReMe 应用，并在已有服务中使用。仅安装 Python 包不会启用任何工作区。
- [原件检索适配器](d12p_archive/README.md)可选，默认关闭。它需要宿主在调用前后核验身份及授权，并显式提供原件后端。手动备份本身不授予检索权限。
- 宿主必须先核实调用者身份、工作区、可见时点、来源和撤回状态。用户输入或模型生成的标识不能作为权限证明。不同域不要共用缓存。权限变化时关闭原读取会话，再构造新的已授权快照。
- [读取接口](d12p_full_date/README.md)默认选择 `full_date`。原文和日期提示合计最多 4,500 个记忆 token，日期提示最多另占其中 256 个。没有合格日期时不追加提示。只有实际展示后才能记录已显示状态。
- 临时回退可传 `open_reader(enabled=False)`。彻底停用时，移除应用启动代码中的适配器注册，关闭相应读取会话并重启原服务。使用专属虚拟环境便于完整撤销安装。停用不需要删除任何记忆、索引或历史记录。

## 许可

本分支的新增代码采用 [Apache-2.0](LICENSE)。[第三方说明](d12p_full_date/NOTICE)列出保留的源码归属和修改范围，包括 [TwinWake](licenses/TwinWake-MIT.txt)、[农历数据](d12p_full_date/clockwork/calendar_zh/calendar_data.py)、tiktoken 和[辅助读取逻辑](d12p_vectors/reader/t11/Ornn-LICENSE.txt)的 MIT 声明。另行获取的模型、词表和数据各自遵循其来源许可。
