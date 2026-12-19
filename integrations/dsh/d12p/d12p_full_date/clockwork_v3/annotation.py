"""Independent display study. Requires a verified selected source, with no prompt changes."""
from __future__ import annotations

import re
from .api import run
from .verified_calendar import CONTRACT, _quote, _veto, DISALLOWED_TEXT, DUPLICATE_NOTICE, SPECULATION
from d12p_full_date.clockwork.api import _visible, Occurrence
from d12p_full_date.clockwork.events import (_PRIVATE,_UNCERTAIN,_RETROSPECT,_HUSH,_CANCEL,_MOVE,_DONE, statements)
from d12p_full_date.clockwork.dates import find,instant
from d12p_full_date.shared.render import block,count_tokens,digest,render,restore

_REMIND=re.compile(
    r"(?:^|[。，,！；;\s]|你|请|记得|帮我|到时|到点|天|日|早|晚|点|钟)(?:再|别忘了?)?(?:提醒我|叫我|给我提个醒|敲我|喊我|别让我忘)|"
    r"\b(?:please )?(?:remind me|nudge me|notify me|don['’]?t let me forget)\b",re.I)
_FIRM=re.compile(
    r"约(?:好了?|了|定|在|的|见)|预约|排班|安排在|定下|定了|定在|订好|说好|讲好|敲定|"
    r"答应|承诺|约着|商量好|轮到|值班|必须|务必|截止|到期|最迟|最晚|"
    r"得(?:去|交|拿|给|记得|缴|还书|付|带|发)|约.{0,6}(?:见面|碰头|吃饭|聚会)|"
    r"要(?:交|付|缴|去|带|参加|给)|前(?:交|发|给|得|还书|还款|付)|"
    r"\b(?:scheduled|promised|reserved|booked|appointment|agreed|confirmed|deadline|must|due)\b",re.I)


def _proof(ctx,root,number,relation):
    """Never display an inferred co-occurrence as a signed state update."""
    from d12p_full_date.links_v3.event_index import _literal_groups
    for group in _literal_groups(ctx,{root}):
        if root not in group.refs or number not in group.refs:
            continue
        primary=[node for node in group.nodes if root in node["source_ids"]]
        secondary=[node for node in group.nodes if number in node["source_ids"]]
        for a in primary:
            for b in secondary:
                if a["item"]!=b["item"]:
                    continue
                if relation=="same_record" and a["id"]==b["id"]:
                    if not set(a["op"]) & {"drop","cancel","replace"}:
                        return {"primary_id":a["id"],"detail_id":b["id"],"operation":"same_record"}
                if relation!="verified_link":
                    continue
                for newer,older in ((a,b),(b,a)):
                    for parent,op in zip(newer["target"],newer["op"]):
                        if parent==older["id"] and op in ("add","confirm","edit"):
                            return {"primary_id":a["id"],"detail_id":b["id"],
                                    "operation":op,"from_id":newer["id"],"target_id":older["id"]}
    return None


def _detail(primary,allowed,clock,selected,memory,ctx):
    for timeline in clock.get("expansion",{}).get("timelines",()):
        if timeline["root"]!=primary["turn"]:
            continue
        for info in timeline["evidence"]:
            number=info["turn"]
            if (info["confidence"]!="high" or info["relation"] not in ("same_record","verified_link")
                    or number not in selected or number not in allowed or number not in primary["required"]
                    or number not in timeline["added"] or number in clock["blocked_turns"]):
                continue
            spoken,_,text=allowed[number]
            if (not 3<=len(text)<=140 or "\n" in text or "\r" in text
                    or any(test(text) for test in (_PRIVATE,_UNCERTAIN,_RETROSPECT,_HUSH,_CANCEL,
                            _MOVE,_DONE,DISALLOWED_TEXT.search,DUPLICATE_NOTICE.search,SPECULATION.search))):
                continue
            if any(anchor.day.isoformat()!=primary["day"] for anchor in find(text,spoken.date())):
                continue
            if memory.count(block(ctx["turns"][number]))!=1:
                continue
            proof=_proof(ctx,primary["turn"],number,info["relation"])
            if not proof:
                continue
            citation={"source":number,"source_clock":spoken.isoformat(),"quote_span":[0,len(text)],
                      "quote_sha256":digest(text),"relation":info["relation"],"confidence":"high","proof":proof}
            return f"[关联原话｜第{number}轮 {spoken.date().isoformat()}] {text}",citation
    return None,None


def annotate(ctx: dict, memory: str, added: list[int], clock_result: dict):
    price=count_tokens(memory)
    audit={"clock_date":"3.0","applied":False,"sources":[],"eligible":[],"source":None,
           "reason":"not_selected","tokens_before":price,"tokens_after":price,
           "before_sha":digest(memory),"after_sha":digest(memory)}
    result={"memory":memory,"edits":[],"audit":audit}
    if not added or not clock_result.get("candidates"):
        return result
    if (memory.count(CONTRACT)!=1 or "\n\n"+CONTRACT not in memory or "【今日事项线索】" in memory):
        audit["reason"]="contract_boundary"
        return result
    current=run(ctx)
    if current!=clock_result:
        audit["reason"]="stale_candidates"
        return result
    selected=set(added)
    candidates={item["turn"] for item in current["candidates"]}
    if not selected.intersection(candidates) or len(selected)!=len(added) or selected.intersection(ctx["delivered"]):
        audit["reason"]="no_verified_source"
        return result
    if render(ctx,sorted(selected))[0]!=memory:
        audit["reason"]="stale_memory"
        return result
    now=instant(ctx["now"])
    day=now.date()
    allowed=_visible(ctx,ctx["domain"],now)
    offset=memory.index(CONTRACT)
    title=f"【今日事项线索】{day.isoformat()} 周{'一二三四五六日'[day.weekday()]}"
    eligible=[]
    for source in current["audit"]["sources"]:
        number=source["turn"]
        if (number not in selected or number not in allowed or not set(source["required"])<=selected
                or number in current["audit"]["blocked_turns"]):
            continue
        spoken,_,text=allowed[number]
        if (source["source_time"]!=spoken.isoformat() or day.isoformat()!=source["day"] or
                now.astimezone(spoken.tzinfo).date()!=day or
                memory.count(block(ctx["turns"][number]))!=1):
            continue
        if any(guard(text) for guard in (_PRIVATE,_CANCEL,_HUSH,_MOVE,
                      DISALLOWED_TEXT.search,DUPLICATE_NOTICE.search)):
            continue
        span=_quote(text,spoken,day)
        if span is None:
            continue
        lo,hi,start,stop=span
        quote=text[start:stop]
        kind="委托提醒" if _REMIND.search(quote) else "当日约定" if _FIRM.search(quote) else "弱线索"
        if kind=="弱线索":
            continue
        matches=[s for s in statements(ctx["domain"],text,spoken.date())
                 if s.anchor and s.anchor.day==day and s.action=="event" and s.anchor.kind==source["kind"]]
        if len(matches)!=1:
            continue
        state=matches[0]
        entry=Occurrence(number,state,spoken,now,terms=state.terms)
        if _veto(ctx,entry,allowed):
            continue
        audit["eligible"].append(number)
        eligible.append((kind,source,span))
    eligible.sort(key=lambda item:(item[0]=="委托提醒",item[1]["priority"]),reverse=True)
    if not eligible:
        audit["reason"]="weak_or_stale"
        return result
    for kind,record,(lo,hi,start,stop) in eligible:
        number=record["turn"]
        spoken,_,text=allowed[number]
        quote=text[start:stop]
        term=text[lo:hi]
        note=f"[{kind}｜第{number}轮 {spoken.date().isoformat()} 用户原话，日期词「{term}」指今天] {quote}"
        detail,citation=_detail(record,allowed,current["audit"],selected,memory,ctx)
        options=([detail,None] if detail else [None])
        for extra in options:
            addition="\n".join([title,note]+([extra] if extra else []))+"\n\n"
            trial=memory[:offset]+addition+memory[offset:]
            total=count_tokens(trial)
            if total>min(4500,ctx["limit"],price+256):
                continue
            edits=[{"offset":offset,"text":addition}]
            if restore(trial,edits)!=memory:
                raise ValueError("non-reversible date annotation")
            source_info={"source":number,"source_clock":spoken.isoformat(),
                         "date_span":[lo,hi],"quote_span":[start,stop],"quote_sha256":digest(quote),
                         "day":day.isoformat(),"kind":record["kind"],"term":term,"level":kind,
                         "detail":citation if extra else None}
            audit.update(applied=True,source=number,sources=[source_info],date_span=[lo,hi],
                         source_clock=spoken.isoformat(),day=day.isoformat(),reason="today",
                         tokens_after=total,after_sha=digest(trial))
            result.update(memory=trial,edits=edits)
            return result
    audit["reason"]="budget"
    return result
