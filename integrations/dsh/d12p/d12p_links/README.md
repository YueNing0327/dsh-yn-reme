# D12P 事务来源适配器

从宿主已授权的用户原话建立当次读取所需的事务节点、出处和前因。默认只在内存中处理，不读取磁盘记录、不写回历史、不调用网络或聊天模型。模块采用 Python 标准库。只有 `enrich` 需要同级 `d12p_full_date` 包和宿主已有的分词词表。

## 直接使用

~~~python
from d12p_links import extract_records, bind_records, validate_records, rank_records

packet = {
    "authorized": True,
    "domain": "example",
    "base": 17,
    "now": "2032-03-05T09:00:00+08:00",
    "question": "松林公开课改到哪天了？",
    "turns": [
        dict(id=8, domain="example", allowed=True, role="user",
             time="2032-03-01T10:00:00+08:00", session="series",
             source="series/m8", user="松林公开课定在周三。"),
        dict(id=17, domain="example", allowed=True, role="user",
             time="2032-03-02T10:00:00+08:00", session="series",
             source="series/m17", user="松林公开课改到周五。"),
    ],
}
notes = extract_records(packet)
assert notes[1]["target"] == [notes[0]["id"]]
assert notes[1]["op"] == ["edit"] and notes[1]["src"] == [[17]]
bound = bind_records(packet, notes)
checked = validate_records(packet, bound)
view = rank_records(packet, checked)
assert view["summary"] == [8, 17]
~~~

提取阶段不读问题。每条节点只用用户自己的文字片段，标题最多 80 个字符，正文最多 256 个字符，完整发言和真实轮号保留在宿主的 `turns` 中。仅当用户明确重复事项主体并陈述修改、补充、取消等动作，且前一条指向唯一时，才自动建立关联。普通标题须同会话。跨会话要求完整主体重复且含带分隔符的明确编号。仅名字相似、重复描述、疑问、假设、多句和无法分辨的指代可能不连边。词面规则仍会漏连或误连，不能代替人工核准或经过评估的语义写入器。

## 使用获准的标准三字段

宿主可直接传已审核、使用**本次包内轮号**的标准记录。每条包含 `domain`、`id`、`item`、`text`、`publish_seq`、`known_at`、`source_ids`、`target`、`op`、`src`。下面演示分两次提供写入结果。

~~~python
from d12p_links import append_records

first = dict(
    domain="example", id="note-a", item="松林公开课", text="原定周三",
    publish_seq=8, known_at=packet["turns"][0]["time"], source_ids=[8],
    target=[None], op=["new"], src=[[8]],
)
revision = dict(
    domain="example", id="note-b", item="松林公开课", text="改到周五",
    publish_seq=17, known_at=packet["turns"][1]["time"], source_ids=[17],
    target=["note-a"], op=["edit"], src=[[17]],
)
previous = append_records(packet, None, [first])
current = append_records(packet, previous, [revision])
assert len(validate_records(packet, current)) == 2
~~~

- `target`、`op`、`src` 按位置一一对应。独立记录用 new 或 none，目标为空。add、edit、confirm、cancel、replace、drop 指向同域、更早发布且标题相同的获准节点。
- 各动作的证据合集必须等于 `source_ids`。轮号和发布时间须指向当前获准历史，不能引用助手、未来、撤回或其他域的信息。原写入器导出的正整数字符串也可识别。校验只证明结构和来源可追溯，无法独立证明外部写入器对语义的每次判断都正确。
- `append_records` 返回新的内存对象，失败时不改变原对象。适配器不持久化任何内容。宿主自行决定是否保存经批准的数据及其权限、版本和撤回策略。
- 跨次使用时只传 `bind_records` 或 `append_records` 返回的完整对象。每次重新授权，并用域、会话、原消息或文本块的稳定来源标识，以及用户原话和发言、可知时刻重新校验。位置变化后可重新映射数字轮号；身份、原文、时点、顺序和权限不符时拒绝。校验摘要只能检测意外变化，授权由可信宿主负责。不要将来源绑定对象或原话作为运行日志发布。

## 接入完整读取

~~~python
from d12p_full_date import render_baseline
from d12p_links import enrich

base = render_baseline(dict(packet, selected=[17], contract="请依据原话回答。"))
prepared = enrich(base, records=current)  # 省略 records 即使用本地提取
assert prepared["accepted"] == [8, 17]
assert prepared["upstream_audit"]["added_turns"] == [8]
~~~

`prepared` 可直接交给已配置的完整读取器。按当前问题对可见事项标题和正文做 BM25 排名。英文按词、中文按相邻双字切分，最多取十个完整事项。没有为摘要固定分配比例，也不把摘要文字插入答题内容。

D12P 先找第一组可完整装入、有已交付出处、没有残缺来源的事项，再从已完整看到的节点沿真实指针向前追溯。若这一步不能覆盖整组、包含后续更新或超出额度，就不能借此补旧证。新增内容只取原始用户发言，保留宿主原有材料，默认总上限 4,500 token。移除新增片段后应逐字还原原包。

`accepted` 反映实际引用次序，`selected` 仍是原生检索选出的候选。`source_map` 保留所有已授权轮号与真实来源。审计字段记录插入偏移、长度、校验值和计数，不复制原话。宿主应在交付前重新核验原包、授权快照和撤回状态。

## 测试

在同时包含各适配包的目录运行以下命令。

~~~sh
python -B -m unittest discover -s tests -p test_d12p_links.py -v
~~~

没有核心包或已验证词表时，渲染测试会明确跳过。该结果仅能证明事务提取、校验与排名，不能宣称完整读取已通过。所有示例均为合成历史。
