# SPDX-License-Identifier: Apache-2.0
"""Run a local example with Python 3.11+ and no model downloads.

From this directory, run python -B -S -X utf8 demo.py on a clean checkout.
The two component previews are independent of the final reader. They do not
write memories, deliver notifications or imply that a model answered.
"""

from __future__ import annotations

import json

from d12p_full_date import block, open_reader
from d12p_full_date.clockwork_v3.api import run as find_due
from d12p_links import bind_records, extract_records, rank_records, validate_records


def sample_packet() -> dict:
    """Create a fictional conversation with one change and one reminder."""
    domain = "photo-club-demo"
    lines = (
        "青石摄影课定在周三上午九点，在南楼102室。",
        "青石摄影课改到了周五下午两点，在北楼306室。",
        "提醒我明天下午四点去社区活动室归还折叠椅。",
    )
    turns = [
        {
            "domain": domain,
            "session": "spring",
            "source": f"msg-{index}",
            "id": index,
            "time": f"2032-05-0{index}T09:30:00+08:00",
            "role": "user",
            "allowed": True,
            "user": text,
            "assistant": "",
        }
        for index, text in enumerate(lines, 1)
    ]
    return {
        "authorized": True,
        "domain": domain,
        "now": "2032-05-04T09:00:00+08:00",
        "base": len(turns),
        "denied": [],
        "turns": turns,
        "question": "青石摄影课改到什么时候，在哪上课？",
        "memory": "【相关记忆】\n" + block(turns[0]) + "\n\n【作答契约】\n依据现有事实回答。",
        "pool": [1],
        "keyword": [1],
        "vector": [],
    }


def linked_packet() -> dict:
    """Extract, bind, verify and rank changes against the authorized originals."""
    packet = sample_packet()
    records = bind_records(packet, extract_records(packet))
    validated = validate_records(packet, records)
    return {**packet, **rank_records(packet, validated)}


def calendar_preview() -> dict:
    """Demonstrate the calendar's candidates using only the synthetic snapshot."""
    packet = sample_packet()
    context = {
        **packet,
        "question": "早上好",
        "turns": {row["id"]: row for row in packet["turns"]},
        "delivered": [1],
    }
    today = find_due(context)
    shown = [item["shown_key"] for item in today["audit"]["sources"]]
    earlier = find_due({**context, "now": "2032-05-03T18:00:00+08:00"})
    # Model a later request after the host actually displayed the reminder.
    repeated = find_due({**context, "shown": shown})
    withdrawn = find_due({**context, "denied": [3], "turns": {i: context["turns"][i] for i in (1, 2)}})
    stages = {"before": earlier, "today": today, "already_shown": repeated, "withdrawn": withdrawn}
    return {stage: [item["turn"] for item in response["candidates"]] for stage, response in stages.items()}


def demonstrate() -> dict:
    packet = linked_packet()
    requested = "full_date"
    with open_reader(vector_mode="off") as read:
        result = read(packet, arm=requested)
    sources = {node["id"]: node["source_ids"] for node in packet["nodes"]}
    return {
        "originals": {turn["id"]: turn["user"] for turn in packet["turns"]},
        "links": [
            {
                "source_turns": cited,
                "operation": action,
                "previous_turns": sources[target] if target is not None else [],
            }
            for node in packet["nodes"]
            for action, target, cited in zip(node["op"], node["target"], node["src"], strict=True)
        ],
        "calendar_candidate_turns": calendar_preview(),
        "reader": {
            "requested": requested,
            "active": result["arm"],
            "reason": result["audit"].get("reason"),
            "added_turns": result["added"],
            "original_preserved": result["memory"].encode("utf-8") == packet["memory"].encode("utf-8"),
        },
    }


if __name__ == "__main__":
    print(json.dumps(demonstrate(), ensure_ascii=False, indent=2))
