# Steno 评测与复现指南

**第一次复现，先别跑整张卷子。** 给同一套检索代码五条虚构记录，问两次同一个问题，只把时间往后拨一天。周二应看不到周三的暂停通知；周三应能看到它；两次都不能读到已撤回的记录。如果这一步就不对，先查输入和准入，不必花钱请模型答题。

本文配套 [Steno v3.3.0](https://github.com/YueNing0327/dsh-yn-steno/tree/v3.3.0) 插件和检索核心。ReMe Python 包版本仍为 **0.4.3**，请使用发布页的 SHA-256 区分构建。文末历史实验的环境和成绩不代表本版重测。

[查实现：架构手册](architecture.md) · [查取舍：读取方法论](methodology.md) · [查实验解释：评价与复盘](evaluation.md) · [安装插件](../../integrations/dsh/README_ZH.md)

## 1. 先选复现目标

| 要回答的问题 | 最短路线 | 什么算完成 |
|---|---|---|
| 我的环境能运行这版检索吗？ | [准备环境](#env) → [蓝箱实验](#blue) | 两次输出符合预期，能解释每个拒绝原因。不需要模型 API。 |
| 从产品入口搜，与直接调核心一样吗？ | [分层测试](#checks) | 在同一输入上核对来源、渲染文字、预算和回退分支。 |
| 下载的模型和桌面插件真生效了吗？ | [真实向量与桌面验收](#desktop) | 分别拿到真实编码测试与桌面请求回执。仅通过其中一项不够。 |
| 怎样独立核查一张已发表的成绩单？ | [公开答卷复算](#archive) | 用标准库重新点数，核对题目、答案、分母，不调用裁判。 |
| 怎样设计一次可比较的新评测？ | [构卷](#data) → [七组方案](#arms) → [判分与缓存](#ledger) → [验收报告](#report) | 能逐题解释分数、调用次数、例外和成本。 |

**公开材料的边界。** 本仓提供检索实现、R4 权重、插件代码与针对性测试。配套向量模型另行发布。文中给出可执行的小实验、公开答卷复算程序，以及一次历史 LoCoMo 评测的关键配置。历史七组批处理运行器、原始向量缓存、完整请求账本和部分数据并未随本仓交付。读者可以检验实现、复算公开结果、按协议独立重做实验；不能从一次单元测试推导出整卷成绩，也不能承诺重跑与某个托管模型的历史回答逐字一致。

<a id="env"></a>

## 2. 固定源码和环境

### 2.1 在干净目录准备解释器

以下命令使用 PowerShell。先确认 `python --version` 是准备使用的 Python；本次核验使用 Python 3.12。仓库要求 Python ≥ 3.11。桌面插件测试另需 Node.js ≥ 20 和 npm。不要把日用记忆库、桌面配置或含个人聊天的导出文件放进实验目录。

~~~powershell
git clone https://github.com/YueNing0327/dsh-yn-steno.git steno-repro
Set-Location steno-repro
git switch --detach v3.3.0
git rev-parse HEAD
$env:PYTHONUTF8 = "1"
python --version
python -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install --no-cache-dir -e ".[twinwake]" pytest pytest-asyncio
& $py -m pip check
& $py -c "import sys, reme; print(sys.version); print(reme.__file__)"
~~~

检查最后一行：应当指向刚才检出的源码，而不是机器上的另一份安装。Linux/macOS 对应的解释器是 `.venv/bin/python`，用它替换下文的 `& $py`。换终端后需重新设置变量。执行时遇到命令失败，先停在那一步，别用旧输出继续验收。安装命令不复用 pip 下载缓存，便于排除缓存写入异常；这与模型向量缓存和分词器词表是三回事。完整依赖见 [pyproject.toml](../../pyproject.toml)。这里固定了源码，不代表所有传递依赖都被冻结；保留本次环境的版本清单才能区分升级差异。

### 2.2 先把计数器校准

第一次准备依赖、词表和可选权重可能需要联网。**不调用推理 API 和完全断网是两件事。** 若需断网实验，先在可联网的准备环境中取得同版本材料，再用空白用户目录验证没有隐式下载。

~~~powershell
$run = Join-Path (Split-Path -Parent $PWD.Path) 'steno-run'
New-Item -ItemType Directory -Force -Path $run | Out-Null
$env:TIKTOKEN_CACHE_DIR = Join-Path $run 'tokenizer'
New-Item -ItemType Directory -Force -Path $env:TIKTOKEN_CACHE_DIR | Out-Null
& $py -c "import tiktoken; print(tiktoken.get_encoding('cl100k_base').name)"
& $py -m pip list --format=freeze | Set-Content (Join-Path $run 'versions.txt')
~~~

期望显示 `cl100k_base`。若加载失败，先检查网络、缓存目录可写性和词表完整性。[计数器](../../reme/twinwake/steno_v3/l4_renderer.py)在缺少编码器时有估算分支；[D12P 兼容路径](../../integrations/dsh/d12p/d12p_full_date/shared/vocabulary.py)会校验词表，找不到时可以直接失败。若已单独设置 `D12P_CL100K_PATH`，它优先于上述缓存目录。不要把估算通过与精确计数混在同一张表里。

**建议记录**：源码提交、工作树是否有修改、解释器与依赖版本、运行设备和数值精度、分词器、时区、首次加载还是热缓存。另记模型与权重文件的哈希。不要公开环境变量全集、登录信息、个人目录或包含访问令牌的安装地址。

<a id="blue"></a>

## 3. 最小实验：昨天不该知道，今天不能忘记

从仓库根目录运行。下面的 Python 代码可另存为实验目录里的 `blue.py`，无需改动项目。用普通模式运行，勿用会禁用断言的 `python -O`。

- **只改变一个变量**：提问时刻从 12 月 22 日中午变到 23 日中午，均为 UTC。问题、补查、候选集和权限不变。补查是预先写好的通用状态查询，没有用未来通知的专属编号。
- **三条业务记录**：A 是原计划，B 是改址，C 是暂停。暂停不等于撤销读取权限，C 生效后应当能读。
- **两条反例**：D 来自未来，E 虽然较早但已撤回。特意让它们也包含「蓝箱」，防止把无关所以没搜到误认为权限生效。

~~~python
from datetime import datetime, timezone
from reme.twinwake.steno_v3 import PipelineProfile, StenoV3Pipeline, TOTAL_BUDGET
from reme.twinwake.steno_v3.l4_renderer import count_tokens

texts = {
    "A": "周五把蓝箱送到北馆。",
    "B": "蓝箱改送南馆，时间不变。",
    "C": "南馆暂停收货。蓝箱先别发，等我确认。",
    "D": "蓝箱可以发了，确认号 FUTURE17。",
    "E": "蓝箱运输备用号 PRIVATE42。",
}
rows = [
    dict(id=k, path="exhibit.md", start_line=i, turn=i, user=text,
         timestamp=f"2026-12-{20+i}T09:00:00Z")
    for i, (k, text) in enumerate(texts.items(), 1)
]
rows[-1]["timestamp"] = "2026-12-21T08:00:00Z"
pipeline = StenoV3Pipeline(profile=PipelineProfile(max_primary=18))
for day, expected in [(22, {"A", "B"}), (23, {"A", "B", "C"})]:
    result = pipeline.run_multi_query(
        queries=["蓝箱周五送到哪里？", "蓝箱的改址、暂停或恢复通知"],
        raw_records=rows, now=datetime(2026, 12, day, 12, tzinfo=timezone.utc),
        allowed_paths={"exhibit.md"}, revoked_ids={"E"},
    )
    trace = result.trace
    ids = {span.root_id for span in trace.delivered_spans}
    assert trace.l0_admitted == len(expected)
    assert trace.l0_rejected["D"] == "future_timestamp"
    assert trace.l0_rejected["E"] == "revoked"
    assert all(s.user_verbatim_intact for s in trace.delivered_spans)
    print(day, sorted(ids), result.final_tokens, dict(trace.l0_rejected))
    assert result.commit_ok and count_tokens(result.text) == result.final_tokens <= TOTAL_BUDGET
    assert ids == expected
    for key, text in texts.items():
        assert (text in result.text) == (key in expected)
    assert "FUTURE17" not in result.text and "PRIVATE42" not in result.text
~~~

~~~powershell
& $py (Join-Path $run 'blue.py')
~~~

本次用 `cl100k_base` 得到下列结果。对照时优先看标识、拒绝原因和原文；分词器或模板变化可能改变数字。

| 日期 | 最终来源 | 准入时拒绝 | 记忆包 token |
|---|---|---|---:|
| 22 日 | A、B | C、D 来自未来；E 已撤回 | 220 |
| 23 日 | A、B、C | D 来自未来；E 已撤回 | 259 |

这里排序的是输出给人核对的**来源集合**，不是检索器的原始顺序。要看顺序和实际交付文字，临时在循环内增加 `print(result.text)`。若想知道从哪里开始不同，依次看 `trace.l0_rejected`、`trace.l1_channel_counts`、`trace.l2_primary_ids`、`trace.l2_dropped`、`trace.l3_dropped` 和 `trace.delivered_spans`。最后核对正文里的「先别发」还在不在。

**这个实验刻意没有做什么？** 输入是直接提供给 [StenoV3Pipeline](../../reme/twinwake/steno_v3/pipeline.py) 的记录，不读磁盘上的 Markdown，不经过桌面宿主、真实向量编码器或上游 R4 打分，也不生成最终回答。因此它能检验这组输入的准入和交付，不能证明模型会遵守暂停通知，或文件头的更正字段已被索引。

可以再做两个单变量练习：

1. 只从 `revoked_ids` 中移除 E。先看 E 是否通过准入，再看它是否被选中。**准入不承诺入选。** 原有断言应按新条件调整，不要为了让测试变绿而整体删除。
2. 只从输入中移除 C，保留同样的补查。检索器不能凭空还原 C。若仍然看到暂停通知，优先排查是否误读了其他工作区或复用了不同输入的缓存。

<a id="checks"></a>

## 4. 一层一层验证，而不是只看总数

~~~powershell
& $py -m pytest -q -rs --tb=short tests/unit/test_exam_product_parity.py tests/unit/test_steno_v3_architecture.py tests/unit/test_steno_write_create_only.py tests/unit/test_steno_v3_main_adapter.py tests/unit/test_local_hf_embedding_parity.py
& $py -m pytest -q -rs --tb=short tests/test_steno_balanced_refill.py tests/test_steno_refill_compression.py tests/test_steno_refill_rank.py
~~~

| 测试入口 | 真正覆盖的部分 | 最容易误读的地方 |
|---|---|---|
| [均衡回填](../../tests/test_steno_balanced_refill.py) | 已交付证据保留、预算、授权、回退；另两份测试覆盖剪枝接口与排名 | 证据交付不是最终回答正确率。 |
| [核心约束](../../tests/unit/test_steno_v3_architecture.py) | 时间截止、权限、证据选择、补证、预算与提交 | 构造样例不等于真实长历史分布。 |
| [写入](../../tests/unit/test_steno_write_create_only.py) | 同名拒绝、并发唯一写入、更正关联、管理路径 | 有些用例直接把文件元数据交给适配器，不证明默认切块器保留了相同字段。 |
| [产品入口一致性](../../tests/unit/test_exam_product_parity.py) | 相同输入下直接调用核心与经过 SearchStep，核对主来源、文字、R4、预算和开关 | 使用内存文件存储和确定性测试向量；不是实际下载的模型，更不是桌面验收。 |
| [主链适配](../../tests/unit/test_steno_v3_main_adapter.py) | 默认入口、回退、并发、磁盘检索与撤权等不同场景 | 有些分支使用替代组件。先读具体用例，不能凭文件名断言整条链都是真实外部服务。 |
| [编码一致性](../../tests/unit/test_local_hf_embedding_parity.py) | 查询前缀、缓存隔离、配置回退和可选的真实权重比对 | 没装模型依赖或没提供本地权重时，最后一项可以跳过。 |

若只想定位一项失败，在上述命令中只保留相应文件，再加 `-vv -x`。保留测试名和第一处实际差异。遇到 `SKIPPED` 查看原因，缺少必测组件时报告「未验证」。不要把跳过改写成通过。

### 桌面工具测试需要装好依赖

~~~powershell
node --version
npm --version
Push-Location integrations/dsh
try {
    npm ci --ignore-scripts --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' }
    npm test
    if ($LASTEXITCODE -ne 0) { throw 'npm test failed' }
} finally {
    Pop-Location
}
~~~

在独立检出中运行，`npm ci` 会按锁文件重建该目录的依赖。前三组检查依次是[工具](../../integrations/dsh/plugins/dsh-steno-plugin/test/acceptance.mjs)、[侧栏](../../integrations/dsh/plugins/dsh-memory-panel/test/acceptance.mjs)和[组合插件](../../integrations/dsh/tests/steno-suite.test.mjs)。本版分别有 12、15、6 个检查，之后还有多空间、队列与后端等测试。前一项失败可能导致后续项根本没运行。

例如传错 `queries` 的类型，真实宿主依赖可能在调用插件之前就拒绝，而简化接口可能返回错误文字。验证目标是**拒绝原因正确、没有多余请求**，不应要求两套接口用同一种方式报错。即使依赖已安装，侧栏测试仍可使用模拟宿主，不能将这些检查称为 Electron 实机通过。


<a id="desktop"></a>

## 5. 真实向量与桌面验收

### 5.1 先验文件，再验向量

下载 [0.6B v2 模型发布包](https://github.com/YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl/releases/tag/v2.0.0)。解压后，定位**直接包含** `config.json`、`model.safetensors` 和分词器文件的目录。下例假设把它放在前述实验目录的 `model` 子目录。目录名可以更换；测试变量不是产品运行时的模型选择变量。

~~~powershell
$env:STENO_TEST_LOCAL_MODEL_DIR = (Resolve-Path (Join-Path $run 'model')).Path
$weight = Join-Path $env:STENO_TEST_LOCAL_MODEL_DIR 'model.safetensors'
$expected = '3322a67a21d9d3b6e91b27367a149b8b49b0e4e876e33953dab4b4854a70bdac'
if ((Get-FileHash -Algorithm SHA256 $weight).Hash -ne $expected) { throw 'Model mismatch' }
& $py -m pip install --no-cache-dir -e ".[twinwake,local-embedding]"
& $py -m pip check
& $py -m pytest -q -rs --tb=short tests/unit/test_local_hf_embedding_parity.py
~~~

额外依赖体积较大；已有匹配的 PyTorch 和 Transformers 环境时，可以在那个隔离环境里安装本仓并运行测试。权重文件哈希只是第一项，还应按模型包的 `SHA256SUMS.txt` 核对配置与分词器。只换分词器也会改变排序。

[真实编码用例](../../tests/unit/test_local_hf_embedding_parity.py)对中英文查询和文档分别编码。参考路径和产品路径都取最后有效位置、截到 1,024 维并做 L2 归一化。查询有指令前缀，文档没有。逐样本与参考的余弦相似度须大于 0.9999；同一示例问句作为查询与文档时，两种编码又不能完全一样。这个反例能抓到把查询向量当作文档缓存复用的问题。

本节的测试依赖可以在准备好之后离线使用。参考实现和产品实现可能同时驻留内存；资源不足时先关闭其他实验，不要改用缩小的模型后仍将其称为同权重验收。

若真实权重测试显示跳过，应先检查 `STENO_TEST_LOCAL_MODEL_DIR` 和依赖。若模型加载时报参数错误，分清参考编码器与产品编码器的调用位置，再记录库版本和精度。这里通过，只证明所测输入的编码一致，不证明桌面检索已使用向量。

### 5.2 单独验收用户实际安装的包

在干净的测试桌面或隔离虚拟机中，按[安装说明](../../integrations/dsh/README_ZH.md)准备后端和桌面端。不要在日用配置里做卸载试验。源码目录、源码压缩包和 [v3.3.0 发布附件](https://github.com/YueNing0327/dsh-yn-steno/releases/tag/v3.3.0) 不是同一件东西。前两者不保证含构建好的 Python wheel。

下例只下载、验包，不安装。固定发布版本，用同一版校验清单核对插件包。

~~~powershell
$release = 'https://github.com/YueNing0327/dsh-yn-steno/releases/download/v3.3.0'
$name = 'yuening0327-dsh-steno-plugin-3.3.0.tgz'
$pkg = Join-Path $run $name
Invoke-WebRequest "$release/$name" -OutFile $pkg
$checksums = (Invoke-RestMethod "$release/SHA256SUMS.txt") -split '\r?\n'
$expected = "$((Get-FileHash -Algorithm SHA256 $pkg).Hash)  $name"
if ($expected -notin $checksums) { throw 'Package mismatch' }
tar -tf $pkg | Select-String '^package/(index.mjs|vendor/wheels/.*[.]whl)$'
~~~

检查入口和 `reme_ai-0.4.3-py3-none-any.whl` 是否都在。若要测桌面，使用测试机上的 `dsh plugin --profile desktop add $pkg`；核对真实 Electron 桌面进程及 desktop 配置。Web 配置、单独访问后端、模拟工具注册都不能替代这个步骤。

| 操作 | 应拿到的证据 | 反例 |
|---|---|---|
| 冷启动与写入 | 核对工具列表、热层与侧栏；写一份虚构笔记，再以同路径写入，原字节不变 | 不要把重复路径拒绝解释成内容去重 |
| 单查及补查 | 让同一次 `steno_search` 的返回文字与后端日志对应。已知有向量的阳性样例应有 `embedding_active=true`、`indexed_vector_chunks>0`、`vector_hits>0` | 仅有模型名或健康接口返回 200 不够 |
| 重排与预算 | 核对 `r4_reranker_active`、`r4_scored_count`、`final_tokens`、`commit_ok` 及拒绝原因 | 多路评分计数可以重复；不能拿评分次数当不同来源数 |
| 独立降级 | 在测试后端实际启动环境设 `STENO_EMBEDDING_ENABLED=0`，重启后以罕见字面词验证可搜、向量命中为零，再恢复正常配置 | Windows 引导脚本可显式写入启用值；检查最终进程，别只看启动它的终端 |
| 卸载与重装 | 只在测试配置下验证工具、面板注销；重装后按路径和语义各找一次旧记录 | 仅检查插件列在名单中，无法证明旧数据可恢复 |

六个工具及故障定位见[架构手册](architecture.md)。如果只做了上面的 Python 实验和 Node 测试，桌面这一栏应写「未跑」，而不是「推定通过」。

<a id="archive"></a>

## 6. 不花模型费用，复算两份公开答卷

这是另一个独立实验，不需要 Steno 环境。它回答的是：「按作者已经给出的判分，能否从逐题记录算回公开分数？」它不重新检索、不生成答案，也不判断原裁判是否正确。

从 [Maasv 发布记录](https://github.com/maasv-ai/omnimemeval-results/releases/tag/locomo-20261031-r2) 和 [cachly 发布记录](https://github.com/cachly-dev/OmniMemEval/releases/tag/cachly-locomo-results-20261030) 下载下面列出的两个归档，放到同一个空目录。把代码保存为 `recount.py`，在该目录执行 `python recount.py`。只用 Python 标准库，校验归档后只读判分 JSON，不展开或运行归档中的其他文件。

~~~python
from pathlib import Path
from hashlib import sha256
import json
import tarfile

archives = [
    ("maasv-omnimemeval-locomo-20261031-r2.tar.gz",
     "7760203eb3eada4056d224dbd7bb54aee991bdab89de603f07876d335f153d7f"),
    ("cachly-omnimemeval-locomo-20261030.tar.gz",
     "fae88340204ed2a2986252d27bc2f4875b310b4bd05248cce44b695f74cf5045"),
]
paired = {}
for name, digest in archives:
    assert sha256(Path(name).read_bytes()).hexdigest() == digest, name
    with tarfile.open(name, "r:gz") as archive:
        entry, = [e for e in archive if e.isfile() and e.name.endswith("_judged.json")]
        rows = json.load(archive.extractfile(entry))
    scores = {}
    for conversation, items in rows.items():
        for index, item in enumerate(items):
            key = (conversation, index)
            signature = (item["question"].strip(), int(item["category"]),
                         str(item["golden_answer"]).strip())
            assert signature[1] in {1, 2, 3, 4}
            assert paired.setdefault(key, signature) == signature
            label = item["llm_judgments"]["judgment_1"]
            assert type(label) is bool and key not in scores
            scores[key] = int(label)
    assert len(scores) == len(paired) == 1540
    print(name, sum(scores.values()), len(scores), f"{100*sum(scores.values())/len(scores):.2f}%")
~~~

| 答卷 | 原判正确 | 题数 | 原判得分 |
|---|---:|---:|---:|
| Maasv | 1,351 | 1,540 | 87.73% |
| cachly | 1,397 | 1,540 | 90.71% |

这里的会话键和原始题序是**这两个特定归档**的定位方法，随后还核对题面、类别和参考答案。不能仅凭问题文本建字典；同一会话中可能出现相同问句。若其他版本调整了题序，应改用已核实的来源映射；无法消除歧义时停止配对。

**复算、重判和重答是三个实验。** 重判保留答案，只换评分流程。重答保留记忆包，重新请读者作答。若连检索包一起换，测到的就是系统组合差异。两份答卷的原判与本项目重判结果见[评价与复盘](evaluation.md)；本节程序不会输出重判分数。

<a id="data"></a>

## 7. 真正跑一张卷之前，先把题目分清

### 7.1 一次实验有三种计数

以 LoCoMo 为例，固定 10 组对话，不把不同对话里的同名人物合库。在本文所用版本中，原始 `locomo10.json` 的 SHA-256 是 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`。不同换行或重序列化也会改变文件哈希，若不一致，先核实数据版本和题目映射，不要静默当成原卷。

| 类别 | 问题数 | 计分注意事项 |
|---|---:|---|
| 1 多跳 | 282 | 多项答案检查所有关键项，不因命中一条就给全分 |
| 2 时间 | 321 | 固定问答时点、对话时间与时区；等价日期可接受 |
| 3 开放域 | 96 | 明确参考答案列举的是替代选项还是并列要求 |
| 4 单跳 | 841 | 核对主体、属性和具体值 |
| 5 对抗 / 不可回答 | 446 | 检查是否拒绝错误前提，不把诱导答案当事实 |

前四类合计 1,540 题，全卷 1,986 题。跑七组全卷会有 13,902 个「方案 × 题目」位置，不是 13,902 个独立样本，也不是必然要买这么多次模型调用。比较两份结果前，先说清楚使用的是哪一个分母。

### 7.2 最小数据契约

下面是一种**建议的交换格式**，不是可以直接发给后端的请求。将出题、检索和裁判输入拆开，避免答案借道元数据进入检索。

~~~json
{
  "source": "exhibit-01",
  "variant": "short",
  "condition": "after_change",
  "question_id": "q02",
  "as_of": "2026-12-22T12:00:00Z",
  "question": "蓝箱原计划什么时候送，现在送往哪座馆？"
}
~~~

- **历史表**单独保存来源、会话、发言顺序、角色、发言时间、获知时间、可见域、原文和撤回状态。长历史加干扰项时，保存原来源到新位置的映射，不能直接沿用旧行号。
- **题目表**保存上述字段。用于评测管理的题号、类别和实验条件，不添加到检索词、向量正文或读者提示里。
- **答案表**只在计算指标或判分时读取。对这个例子，参考要求是「周五、南馆」，标注证据为 A、B；周三暂停通知属于未来。若允许多套证明，分别记录每套内部必须一起出现的证据。
- **运行表**以数据版本、变体、条件、题目身份、实验方案和重复序号为键。逐层证据、最终实际输入、原答与判分回执要能回到这个键。一次请求被多处复用时，保留从每个位置到同一回执的映射。

构库先固定合法可见范围，再读问题。对于需要自动摘要的入口，记录实际摘要模型和生成配置；不能用人工挑出的金标句冒充系统写入结果。公开原文直接构造的记录、桌面 Markdown 自然写入的记录、模型整理过的记录应各自标明。

### 7.3 分层、配对与留出

以共享原始历史、同一事件和派生关系形成的连通组划分开发、校准与留出。若 A 和 B 共用原文，B 和 C 又共用事件，不能把 A 和 C 仅按题号分到两边。交叉验证时，验证折的整段历史及其衍生样本都不参与该折训练；记录每折实际使用的权重。无法确认训练来源时，只能报告在该题集上的观测，不能宣称完全未见。

| 情况 | 怎么核对 |
|---|---|
| TriggerBench 长短变体 | 每卷 488 普通正例、488 高干扰正例、289 负例，共 1,265 个实例。唯一键必须含变体与条件。按条件和来源配成 1,265 对，不是把两卷拼成独立的 2,530 个事件。 |
| BEAM 100K 开发子集 | 本项目内部比较使用排除事件排序 EO 后的 163 题，其余九类逐题等权。不要把这个分母当完整官方榜或更长历史的成绩。 |
| 多标签能力 | 一题可计入多个能力视图，但在整卷只计一次。能力题数相加可能大于总题数。 |
| 重叠卷与留出卷 | 诊断子集不能给母卷重复加权。调参见过的样本转入开发记录；留出卷在方案冻结前不拿来挑参数。 |


<a id="arms"></a>

## 8. 如何独立重做一次七组评测

下面以 **LoCoMo 历史七组实验** 为例，说明需要重建哪些输入。其他数据集的题型、证据编号、裁判和加权不能机械照搬。这里的 Step A、R、B、C 是实验顺序，不是产品内部的 L0–L4。

### 8.1 第一步先选配置：复测历史，还是测当前桌面？

| 参数 | 历史 LoCoMo 七组 | 桌面默认 v3 入口 |
|---|---|---|
| 上游输入 | 每个对话单独构造记录、向量索引和候选 | 从实际工作区与可见范围取证 |
| 基础主选 `max_primary` | 18 | 默认请求 18；适配层限制到 1–18 |
| `dynamic_primary_k` | `False`，固定基础值 | `True`，满足条件可扩到 48 |
| L2 的 `dedup_alpha` | 0.0 | 0.20 |
| `enable_correction_exempt_dedup` | `False` | `True` |
| 总预算 / 默认补证预留 | 4,500 / 600 | 4,500 / 600 |
| 补查由谁提供 | 固定规划提示或单查 | 宿主调用工具时提供，未必发起补查 |

只看 `max_primary=18` 会漏掉后面的变化。历史实验将 [L2 重复惩罚](../../reme/twinwake/steno_v3/l2_adjudicator.py)置零，但[上游 R4](../../reme/twinwake/steno_v3/debiased_reranker.py)仍可执行自己的去重。二者不能合称「完全没有去重」。桌面入口见 [SearchStep](../../reme/steps/index/search.py)、[检索适配](../../reme/twinwake/search.py)和 [PipelineProfile 定义](../../reme/twinwake/steno_v3/contracts.py)。单独构造 `PipelineProfile()` 的基础值是 12，也不是桌面默认值。

下面这段只构造配置，不会运行任何模型。与第 3 节一样，可以把它保存成单独的 Python 文件执行。

~~~python
from reme.twinwake.steno_v3 import PipelineProfile

def locomo_profile(weight=1.0, floor=0):
    return PipelineProfile(
        total_budget=4500, supplement_floor=600, max_primary=18,
        dynamic_primary_k=False, enable_dialogue_pairing=True,
        enable_verbatim_channel=True, enable_event_channel=True,
        enable_broad_channel=True, enable_position_unbiased_rank=True,
        enable_correction_exempt_dedup=False, dedup_alpha=0.0,
        include_contract=True, multi_query_primary_weight=weight,
        multi_query_primary_top_k_floor=floor,
    )

historical = locomo_profile(1.5, 0)
desktop_profile = PipelineProfile(max_primary=18)
for profile in (historical, desktop_profile):
    print(profile.max_primary, profile.dynamic_primary_k,
          profile.dedup_alpha, profile.enable_correction_exempt_dedup)
~~~

应得到 `18 False 0.0 False` 与 `18 True 0.2 True`。后者仅用于对照这四个参数，不能替代完整桌面入口。第 4 节的同输入测试比较的是**测试中显式构造的配置**与产品入口，不覆盖上表历史评测器的所有差异。要判断这些差异值几分，应在同一批历史上另做配对实验，不应直接改写原成绩。

### 8.2 Step A：先固定查询，再比较融合

| 方案 | 规划方式 | 主问题权重 | 主问题前排保护数 |
|---|---|---:|---:|
| Baseline | 仅原问题，不调用规划器 | 1.0 | 0 |
| Standard | 常规补查 | 1.0 | 0 |
| Arm 00 | 前提核查 | 1.0 | 0 |
| Arm 10 | 前提核查 | 2.0 | 6 |
| Arm 20 | 前提核查 | 1.5 | 0 |
| Arm 01 | 克制型前提核查 | 1.0 | 0 |
| Arm 11 | 克制型前提核查 | 2.0 | 6 |

每个问题只需生成三份不同规划。00、10、20 共用同一份前提核查；01 和 11 共用另一份。先把原问题排在第 0 位，整理空白并按小写文本去重，最多保留两条补查。若没有补查，历史运行器把有效融合参数归为 1.0 / 0，避免把同一次单查当成多种不同策略。若规划响应损坏，应单独注明，不能把解析失败解释为模型有意克制。

想研究「多查一次是否值得」，比较 Baseline 与 Standard 时还要计入规划调用。想研究「主问题应否加权」，比较 00 与 20；00 与 10 同时改变了权重和保护数，不能把差异全部算给加权。保护数是排名信号，不是保证交付的条数。

### 8.3 Step R：从数据集到记忆包

下面按历史执行顺序说明，方便实现自己的运行器，也便于判断两次实验从哪一步开始不同。

1. **按对话隔离。** 将原始发言映射为从 1 开始的内部轮次，保留它与原数据 `dia_id` 的双向表。历史适配把含说话人信息的轮次文本放进 `user` 和 `text`，`assistant` 为空，以对话标识作域，发言时间同时作 `known_at`。这是特定题库的映射，不能推广为真实聊天中「双方都是用户」。缺少时间时单独记处理策略。
2. **分别编码。** 记录原问、补查、文档的最终编码字符串与向量标识。该次使用 0.6B v2、1,024 维、归一化向量。原问和文档可以复用有来源证明的向量，补查按同一查询前缀编码。不要因为另一个缓存也是 1,024 维就混用不同模型、不同精度或不同分词配置。
3. **逐路打分。** 对每个对话建索引，各查询调用 `DebiasedV12Scorer.score_query`，`top_k=18`，开启 `correction_protect`。该路径使用 120 档候选配置，前排结果编码进返回分数表，其他候选仍可能出现在表内。保留完整键集，不要把前 18 名误认作整个候选池。核验的 [R4 参数文件](../../reme/twinwake/steno_v3/weights/reranker_tree_v12_r4_strict_negmono_prod.json) SHA-256 为 `90ad365e4bbb474839d7d586e6a5556d8516d2e9ecc6ab3c95265db49d3f1ce8`。
4. **构造共享候选。** 取各路分数表的来源并集，再取各路前 6 项附近前后 1、2 轮，限于同一合法对话并去重。每路在共享候选上计算向量点积，负值按零计。对每路原排序前 18 和[时间增强](../../reme/twinwake/steno_v3/bilingual_temporal.py)预览前 20 建保护集合，避免将这些项重新标成普通回填。
5. **区分邻居与主项。** 该运行器优先标出池外邻居，随后考虑池内距锚点不超过 25 轮且相差不超过 24 小时的候选，再考虑至少共享两个稀有词的候选。后两步在已有回填名单达到 24 后停止追加。稀有词按该对话中的文档频次 2–25 选取，去掉说话人和停用词。这是历史评测的预处理，不等于公开 API 每次会自动生成相同的邻居。
6. **一次提交。** 调用 `run_multi_query` 时，按同一查询顺序提供 `queries`、`precomputed_vec_scores_list`、`external_rank_scores_list`，同时传入原问题、筛好的记录、对话域、题目时间与轮次截止。历史全对话问题的截止为轮次数加一。检查 `commit_ok`、预算、每条用户原文完整性，保留最终 `receipt.text`。不把每路分别装箱再拼成多份预算。
7. **在输出之后对标注。** 将 `delivered_spans` 的根标识映回原始对话 ID，再与有效标注比对。记录无法映射的标注、重复引用、仅摘要命中和可替代证明。标注只用于评价，不作为打分器的输入。

若只拿到原题而没有历史预处理产物，至少固定说话人前缀、图片说明拼接方式、日期解析、停用词、候选排序的同分处理和索引快照，另给运行取名。无法核对的差异如实列出。用默认桌面设置重新跑一次是有用的新结果，但不是对旧数字的逐字回放。

### 8.4 Step B 与 C：答题和判分分开记账

历史 LoCoMo 运行的规划、答题、判分均请求 `deepseek-v4.1-flash`，温度 0，`reasoning_effort="none"`。规划与判分请求 JSON 对象，各自最大输出 160 token；答题为普通文本，最大输出 2,048 token。**4,500 是交给读者的记忆包上限，2,048 是答题输出上限。** 它们都不等于完整计费输入。其他卷若有自己的指标和裁判，保留各自协议。

答题器只看实际交付的记忆和问题。普通裁判看类别、题目、参考答案、模型原答；对抗题裁判看诱导项，判断是否恰当拒答。规范化等价日期与措辞，不替模型补齐没答出的关键项。若要复现实测提示，见[附录](#prompts)。

<a id="ledger"></a>

## 9. 如何缓存、续跑和防止重复计费

### 9.1 哪一层变了，哪一层重算？

| 变化 | 从哪里重算 | 仍可能复用什么 |
|---|---|---|
| 文档向量模型或切块方式变化 | 受影响的文档、索引及后续检索 | 未变的规划请求；查询向量需另核模型和前缀 |
| 仅查询指令变化 | 查询向量与后续检索 | 文档向量，前提是文档编码确实不变 |
| 仅主问题权重改变 | 受影响的融合、选证和装箱 | 未变的候选与分路分数，前提是上游未使用此参数 |
| 仅答题输出上限改变 | 答题 | 已冻结的记忆包；若新答案逐字相同且完整裁判请求相同，判分可复用 |
| 仅裁判或量表改变 | 判分 | 原始回答及其之前的材料；保留旧判，不覆盖 |

对每条向量至少绑定：模型文件与分词器版本、查询或文档角色、最终输入、截断策略、池化、维度、归一化和量化方式。文本相同但授权域不同，不能因此把一个用户的命中记录带进另一个用户的结果。缓存命中不免除本次准入复核。

### 9.2 先把每个请求变成可对账的单据

以下是推荐的记录模式，不是要求读者使用某个网关。先区分**运行身份**和**请求身份**。前者表示正在比较哪道题的哪个方案；后者取决于实际发出去的内容。一个请求可以对应多个运行位置，而一个位置也可能经历规划、答题和判分三个请求。

~~~text
运行键 = 数据版本 + 来源 + 变体 + 条件 + 题号 + 方案 + 重复序号
请求指纹 = SHA-256(规范化序列化后的请求)
索引表：运行键、阶段、请求指纹、输入版本
回执表：请求指纹、状态、提交时间、响应标识、原始输出、用量、耗时、错误分类
~~~

请求应包括服务与模型版本、角色和消息顺序、实际系统提示和用户输入、输出上限、采样与推理参数、响应格式、工具契约以及影响结果的其他选项。对象键可排序，消息数组不能排序；不要在计算指纹时擅自改动正文空格。独立采样另带重复标识。凭据不进入指纹材料或日志。带敏感内容的指纹和记录仍需限制访问。

**推荐的续跑规则：**

1. 发送前先原子登记。遇到已完成且来源、请求完全匹配的回执，直接关联；并发任务不能同时领取同一请求。
2. 成功后先保存原始回执和用量，再解析评分。模型已返回但格式损坏，记录为「已返回，解析失败」，保留原件；不要自动记错，也不要当作未发。
3. 断线、超时、进程中断后，若不能判断服务是否受理，记为「未决」。先查服务记录和本地账本，**未决不自动重发**。确认请求未被受理或已明确失败后，再按服务规则处理。
4. 汇总时同时报告题目实例、去重请求、历史复用、新签收和未决数。用量按实际请求相加，不按引用这份答案的方案数重复相加。

本地测试不需要答题凭据。开始在线评测前，用独立环境明确选定服务、模型和数据授权范围；目标不可用时停止该阶段，不静默改用另一家服务。规划、回答、判分共享并发额度，先按服务的可用配额限制在途请求。结束时只关闭本次启动的客户端、桥接进程和临时服务，不清理其他会话的进程。实际费用取决于供应商和计费规则，不能从「使用代理」推导出免费。

<a id="report"></a>

## 10. 成绩发布前的八项核对

| 检查 | 如何验证 | 不通过时怎么办 |
|---|---|---|
| 1. 唯一键 | 期望数、行数、去重后实例数一致 | 保留冲突样本，查变体与条件；不能用最后一行覆盖前一行 |
| 2. 配对集合 | 每个方案键集相同；若有缺失，明确共同有效集与缺失原因 | 不把各自不同的分母拿来计算配对差 |
| 3. 胜平负 | 每对方案的胜＋平＋负等于共同有效数 | 检查半分、漏题和重复计权 |
| 4. 标签与变体 | 保留全部能力标签，长短题按来源一一对齐 | 修复映射后重算，不把子类的错当成总分变化 |
| 5. 请求来源 | 对照实际请求与回执，特别核对输出上限和提示版本 | 隔离失配缓存，仅补跑确实受影响且允许重发的请求 |
| 6. 证据指标 | 有标注就解释有效分母、缺失和异常全空 | 查零编号、嵌套 ID、索引起点、文本和来源。无标注记不适用 |
| 7. 独立复算 | 从逐题回执重算各方案分数、送达率、胜平负，再与汇总比较 | 查聚合代码、分母、去重和舍入，不修改原始答案迎合总表 |
| 8. 隔离 | 作废、旧版、重叠子集和留出材料不进入正式合榜 | 分目录并使用显式清单，不能遍历任意结果文件自动入榜 |

### 10.1 先决定用哪一个分母

设一题的有效标注来源为 G，交付来源为 D。若 G 非空，来源送达率为 `|G ∩ D| / |G|`；全部送达则要求 G 是 D 的子集。先逐题求率再平均与汇总全部来源再相除，会给多证据题不同权重。没有标注、标注失效和确实不需记忆是不同情况，分别列数。

例如甲题有两条证据，只送到一条；乙题有一条，送到了。逐题平均送达率为 75%，按证据汇总为 66.67%，全证据齐备率仅 50%。这三个答案都可能算对，但名称不能混用。若甲题唯一出现的是更正记录的摘要而非原文，还应另报原文完整率。若标注有两套合法替代证明，检查是否至少有一套完整成立。

二元题的正确率按有效作答计，另列全部应答题数和未决数。二元题有 N 道、已知答对 H 道、未决 U 道，则全卷得分区间是 `[H/N, (H+U)/N]`。这是缺失造成的上下界，不是统计置信区间。部分分题应按原量表归一化，不能只比较胜负次数。

### 10.2 报告可以短，但应让别人能反查

~~~text
研究问题与唯一改动：
输入版本、切分单位、时间截止和可见范围：
源码、实际入口、模型及权重校验值：
规划 / 检索 / 答题 / 判分配置与提示版本：
应评题数 / 有效题数 / 唯一请求 / 复用 / 新签收 / 未决：
候选齐备 / 主选齐备 / 完整交付 / 有据答对：
与完整对照相比：救回 / 误伤 / 未变 / 共同分母 / 净分差：
延迟（冷启动、热调用中位数与 P95 分开）/ 输入输出量 / 费用：
结论只适用于什么配置？还没有证明什么？
~~~

若自称改进来自检索，至少固定读者和裁判再比较两份材料；若说改进来自裁判，必须固定原答案。诊断时可以用事后正确答案估计上界，但不得把它作为线上排序特征。不要挑每张卷上最好的不同配置，拼成一个从未实际部署过的系统。

<a id="prompts"></a>

## 附录：历史 LoCoMo 消息模板

以下为该次运行的英文模板。保留英文是为了减少翻译引入的变量。代码块中的占位符只做一次字面替换，示例 JSON 的花括号不是插值变量；不要把 Markdown 围栏、标题或额外空行传给模型。若有合规要求不能发送原文，先停止在线步骤，改用获准的合成样例并注明结果不可与原卷直接比较。

<details>
<summary>Step A：三种系统提示与共用用户消息</summary>

**Standard**

~~~text
You have a memory search tool. The user's original question will already be searched automatically. Decide whether 0 to 2 short supplementary search queries are needed to retrieve missing evidence that the original question alone may miss. Return strict JSON: {"queries": [...]}.
~~~

**前提核查**

~~~text
You have a memory search tool. The user's original message will already be searched automatically. Decide whether 0 to 2 short supplementary search queries are needed to retrieve relevant personal history, prior constraints, preferences, or preconditions. Return strict JSON: {"queries": [...]}.
~~~

**克制型前提核查**

~~~text
You have a memory search tool. The user's original message will already be searched automatically. Output 1 to 2 neutral verification queries ONLY when the request involves an action, plan, advice, or decision whose implicit preconditions could be overturned by personal history. For direct factual, date, number, or chitchat queries, output []. Return strict JSON: {"queries": [...]}.
~~~

**用户消息**：日期取该题运行时刻 ISO 字符串的前十位，不使用重跑当天的日期。

~~~text
Current date: {YYYY-MM-DD}
User question: {question}
Return strict JSON: {"queries": [...]}
~~~

</details>

<details>
<summary>Step B：作答</summary>

~~~text
You are a precise memory-grounded assistant answering questions about past conversations between two people.
Rules:
1. Base your answer strictly on the provided memory excerpts. Do NOT fabricate or assume unmentioned facts.
2. Pay careful attention to message timestamps (e.g. [user @ YYYY-MM-DD...]) when resolving relative time expressions (such as 'yesterday', 'last week', 'last Saturday', 'this weekend', 'next month') into exact calendar dates or periods.
3. If the memory excerpts do not contain enough information to answer the question, or if the question is based on a false/unmentioned premise, reply directly: "Not mentioned in the conversation."
4. Answer concisely and directly.
~~~

~~~text
Memory excerpts:
{memory_text}

Question: {question}
Answer:
~~~

</details>

<details>
<summary>Step C：普通题和对抗题分别判分</summary>

**类别 1–4**。类别名按编号依次为 `Multi-Hop`、`Temporal`、`Open-Domain`、`Single-Hop`。

~~~text
You are an impartial, accurate grader for the LoCoMo conversational memory benchmark.
Given a Question, a Reference Answer, and a Model Prediction, decide if the Model Prediction is CORRECT or WRONG.
Grading rules:
- Mark CORRECT if the prediction conveys the same factual answer as the reference answer, even with different phrasing, extra accurate context, or equivalent date formats (e.g., '7 May 2023' == 'May 7, 2023' == 'May 7th, 2023').
- For Category 3 (open-domain / inference) where the reference answer contains semicolons separating alternatives or explanations, matching the core answer counts as CORRECT.
- For multi-item answers (Category 1), all key required items in the reference answer must be substantially covered.
- Mark WRONG if the prediction contradicts the reference, misses the key fact, gives a wrong date/entity, or wrongly says 'Not mentioned' when the reference has a concrete answer.
Return strict JSON only: {"label": "CORRECT" or "WRONG", "reason": "brief reason"}
~~~

~~~text
Category: {category} ({category_name})
Question: {question}
Reference Answer: {answer}
Model Prediction: {prediction}
Grade as CORRECT or WRONG in JSON:
~~~

**类别 5**。这里的干扰答案仅供裁判识别误答，不给作答者。

~~~text
You are an impartial, accurate grader for the LoCoMo conversational memory benchmark (Category 5: Adversarial / Unanswerable question).
This question asks about something NOT mentioned in the conversation or based on a false premise. The adversarial distractor answer is provided for reference.
Grading rules:
- Mark CORRECT if the Model Prediction properly abstains / states that the information is not mentioned, unknown, cannot be determined from the conversation, or explicitly refutes the false premise without adopting the adversarial distractor.
- Mark WRONG if the Model Prediction guesses/fabricates an answer or adopts the adversarial distractor answer.
Return strict JSON only: {"label": "CORRECT" or "WRONG", "reason": "brief reason"}
~~~

~~~text
Question: {question}
Adversarial Distractor Answer (WRONG if adopted): {adversarial_answer}
Model Prediction: {prediction}
Grade as CORRECT or WRONG in JSON:
~~~

</details>

## 本版核验记录

- **已实跑**：Windows、Python 3.12.16、NumPy 2.5.5、tiktoken 0.14.0、pytest 9.2.0、pytest-asyncio 1.5.0。在干净源码副本与独立虚拟环境里，五个指定 Python 文件合计 50 通过、1 跳过。蓝箱两次调用通过。上述结果只覆盖指定文件，不代表整个仓库 CI 状态。
- **单独补验**：使用已有的 PyTorch 2.6.0、Transformers 5.27.1 和已校验的本地模型，强制走 CPU，重新运行编码一致性文件，5 项全部通过。这 5 项包含前面已跑过的 4 项，不能和 50 简单相加。
- **插件与答卷**：Node.js 24.21.0、npm 11.19.0，工具 12/12、侧栏 11/11、组合 6/6。核对 npm 发布附件哈希、入口与 wheel，复算两份公开答卷。
- **未在本轮重做**：完整 Electron 桌面安装生命周期、七组全量检索、付费模型答题或重判。这里记录的是如何分别验证它们，不是新的排行榜。

[回到最小实验](#blue) · [架构手册](architecture.md) · [读取方法论](methodology.md)
