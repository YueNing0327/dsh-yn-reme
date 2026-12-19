"""V2 calendar tag. Derived from the frozen V1 verifier; other verified arms may coexist."""
from __future__ import annotations

from .api import run
from d12p_full_date.clockwork.events import statements, _UNCERTAIN, _RETROSPECT, _GUESS, _WEAK, _FIRM
from d12p_full_date.clockwork.dates import find, instant
import re


def annotate(ctx: dict, memory: str, added: list[int], clock_result: dict) -> dict:
    """Return separate, reversible edits on top of an already packed clock-only result."""
    from d12p_full_date.shared.render import block, count_tokens, digest, render, restore

    original_tokens = count_tokens(memory)
    audit = {"clock_date":"2.0","eligible":[],"applied":False,"source":None,"reason":"inactive",
             "tokens_before":original_tokens,"tokens_after":original_tokens,
             "before_sha":digest(memory),"after_sha":digest(memory)}
    result = {"memory":memory,"edits":[],"audit":audit}
    if not added or not clock_result.get("candidates"):
        return result
    # Validate the input against the same live clock and source snapshot, not a caller-supplied label.
    current = run(ctx)
    if current != clock_result:
        audit["reason"] = "stale_candidates"
        return result
    selected = set(added)
    proposed = {item["turn"] for item in current["candidates"]}
    if selected.isdisjoint(proposed) or len(selected)!=len(added) or not selected.isdisjoint(ctx["delivered"]):
        audit["reason"] = "no_verified_clock_source"
        return result
    expected, _ = render(ctx,sorted(selected))
    if memory!=expected:
        audit["reason"]="stale_memory"
        return result
    for source in current["audit"]["sources"]:
        tid = source["turn"]
        if tid not in selected or not set(source["required"]) <= selected or not source.get("trusted"):
            continue
        row = ctx["turns"][tid]
        text = row["user"]
        now = instant(ctx["now"])
        spoken = instant(source["source_time"])
        local = instant(source["observed_time"])
        if source["day"]!=now.date().isoformat() or source["day"]!=local.date().isoformat():
            continue
        if len(text)>300 or _UNCERTAIN(text) or _RETROSPECT(text) or _GUESS(text) or _WEAK(text):
            continue
        if re.search(r'不是|应该|本来|曾经|改到|改成|改期|如期|改为|有空再|[“”「」『』"?？]|'
                     r'\b(?:used to|not|except|supposed|previously|was|earlier|might)\b',text,re.I):
            continue
        parsed = statements(ctx["domain"],text,spoken.date())
        if len(parsed)!=1 or parsed[0].action!="event" or parsed[0].score < .83:
            continue
        event = parsed[0]
        if not (event.explicit or _FIRM(text)):
            continue
        anchors = find(text,spoken.date())
        if (len(anchors)!=1 or anchors[0].day!=now.date() or anchors[0].kind!=source["kind"]
                or anchors[0].kind in {"weekly","daily","monthly","annual","weekday"}):
            continue
        rendered = block(row)
        if memory.count(rendered)!=1:
            continue
        offset = memory.index(rendered)+rendered.index("\n")+1
        if not memory[offset:].startswith(f'[{row["time"]}] 用户：'+text):
            continue
        audit["eligible"].append(tid)
        label = f'[事项日期 {source["day"]}，今日]\n'
        updated = memory[:offset]+label+memory[offset:]
        after_count = count_tokens(updated)
        if after_count > min(ctx.get("limit",4500),4500):
            audit["reason"]="budget"
            continue
        edits = [{"offset":offset,"text":label}]
        if restore(updated,edits)!=memory:
            raise ValueError("date display failed to round-trip")
        audit.update(applied=True,source=tid,reason="today",tokens_after=after_count,
                     after_sha=digest(updated),day=source["day"],
                     source_clock=source["source_time"],date_span=[anchors[0].start,anchors[0].stop])
        result.update(memory=updated,edits=edits)
        return result
    if audit["reason"]=="inactive":
        audit["reason"]="not_single_verified_date"
    return result
