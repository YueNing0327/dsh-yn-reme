"""Time-first calendar retrieval. Only authorized user turn IDs can leave this module."""
from __future__ import annotations

from collections import Counter
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re

from d12p_full_date.clockwork.api import (_visible, _relations, _witness, _inactive, _same_event, _shown,
                           _predecessor, Occurrence)
from d12p_full_date.clockwork.dates import instant
from d12p_full_date.clockwork.events import (opening, keys, _DISTRESS, _PRIVATE, _HUSH, _ASKED, _MOVE,
                              _DONE, _CANCEL, _NEGATIVE)
from .temporal import parse, _HUSH_MORE, _ACK, _ASSISTANT_CUE, _UNDONE, _DONE_MORE


def conversation(text):
    if not isinstance(text,str) or not text.strip() or len(text)>2048:
        return "closed"
    if _PRIVATE(text) or _HUSH(text) or _HUSH_MORE.search(text) or _DISTRESS(text) or _ACK.search(text):
        return "quiet"
    kind=opening(text)
    if kind in ("explicit","implicit"):
        return kind
    if re.search(r"还记得|之前|上次|以前|曾经|原来|哪天|历史|当时|原话|上回|"
                 r"\b(?:previously|history|last (?:week|month|time)|remember when|did i|was i|when did|back then)\b",text,re.I):
        return "historical"
    if re.search(r"(?:写|改|分析|检查|调试|生成|实现|运行|打开).{0,10}(?:程序|代码|脚本|部署|补丁|数据|项目|命令|文件)|"
                 r"翻译|计算|数学题|求解|总结|解释|编程|调试|新闻|资讯|实时|最新消息|"
                 r"\b(?:write|generate|debug|fix|compile|explain|translate|calculate|analyze|summarize|compute|"
                 r"what is the|how many|how much|how long|latest news|look up|search for)\b",text,re.I):
        return "focused"
    # A question on another subject is not an opt-out. Only high-confidence
    # commitments are recalled in this mode, and nothing is pushed to a user.
    if _CANCEL(text) or _MOVE(text) or _DONE(text) or _DONE_MORE.search(text):
        return "updating"
    return "incidental"


def _active_reminder(text,event):
    if not isinstance(text,str) or not text.strip() or not _ASSISTANT_CUE.search(text):
        return False
    if re.search(r"明天|后天|到时候|到时|我会|我将|会提醒|帮你记下|"
                 r"\b(?:tomorrow|later|will|i['’]ll|i can|i could|would you|scheduled)\b",text,re.I):
        return False
    return bool(event.terms & keys(text))


def _was_seen(ctx, event, history, domain):
    if _shown(ctx,event,domain):
        return True
    prior=ctx.get("shown_events",())
    for record in prior:
        if not isinstance(record,dict) or record.get("domain")!=domain or record.get("turn")!=event.turn:
            continue
        try:
            timestamp=instant(record["time"])
        except (KeyError,TypeError,ValueError,OverflowError):
            continue
        if event.spoken<=timestamp<=event.local and timestamp.astimezone(event.local.tzinfo).date()==event.local.date():
            return True
    for tid,(spoken,known,text) in history.items():
        if tid<event.turn or spoken<event.spoken:
            continue
        if spoken.astimezone(event.local.tzinfo).date()!=event.local.date():
            continue
        if _active_reminder(ctx["turns"][tid].get("assistant",""),event):
            return True
    return False


def _usable(event, parsed, mode):
    importance=event.priority
    if parsed.state.witness_required and not event.diary_support and not (parsed.direct or parsed.firm):
        return "unconfirmed_activity"
    if mode=="incidental":
        # A routine is not a warrant to interrupt another task. Explicit requests,
        # a dated deadline or a booked event with a clock have stronger standing.
        if not (parsed.direct or parsed.deadline or parsed.firm or
                parsed.exact and event.diary_support and importance>=5.0):
            return "low_priority_while_busy"
    if not (parsed.direct or parsed.deadline or parsed.firm or parsed.state.action=="move" or
            parsed.state.anchor.kind in ("daily","weekly","monthly","annual") or
            (parsed.state.anchor.day-event.spoken.date()).days<=1 or importance>=3.3):
        return "insufficient_priority"
    return None


def run(ctx: dict) -> dict:
    mode=conversation(ctx.get("question",""))
    audit={"clock_version":"2.0","mode":mode,"now":str(ctx.get("now","")),
           "triggered":False,"sources":[],"suppressed":{},"blocked_turns":[]}
    answer={"candidates":[],"audit":audit}
    domain=ctx.get("domain")
    if not isinstance(domain,str) or not domain.strip() or mode in ("closed","quiet","updating","historical","focused"):
        audit["reason"]="invalid_scope" if not domain else mode
        return answer
    try:
        now=instant(ctx["now"])
        zone=ZoneInfo(ctx["clock_zone"]) if ctx.get("clock_zone") else None
    except (KeyError,ValueError,TypeError,OverflowError,ZoneInfoNotFoundError):
        audit["reason"]="invalid_clock"
        return answer
    granted=_visible(ctx,domain,now)
    available={tid:item for tid,item in granted.items()
               if ctx["turns"][tid].get("scope",domain)==domain
               and not any(ctx["turns"][tid].get(field) for field in ("private","ban","deleted"))}
    delivered=set(ctx.get("delivered",()))
    closed=set(ctx.get("closed_turns",()))
    events=[]
    updates=[]
    profiles={}
    inspect=set()
    for tid in sorted(available):
        spoken,known,text=available[tid]
        if zone:
            spoken=spoken.astimezone(zone)
        local=now.astimezone(spoken.tzinfo)
        for record in parse(domain,text,spoken):
            statement=record.state
            entry=Occurrence(tid,statement,spoken,local,terms=statement.terms)
            if statement.action!="event":
                updates.append(entry)
            if statement.anchor:
                events.append(entry)
                profiles[id(entry)]=record
                if entry.due:
                    inspect.add(tid)
    audit["raw_due_count"]=len(inspect)
    if not inspect:
        audit["reason"]="no_due"
        return answer
    links,mentions=_relations(ctx,available,domain,now,inspect)
    for change in updates:
        if change.state.action!="move":
            continue
        old=_predecessor(change,events,links)
        if old:
            change.parent=old.parent or old.turn
            change.terms |=old.terms
    already=[]
    usable=[]
    blocked=Counter()
    block_ids=set()
    for event in events:
        if not event.due:
            continue
        record=profiles[id(event)]
        minute=event.local.hour*60+event.local.minute
        reason=_inactive(event,updates,links,closed)
        if not reason and event.state.action=="move" and event.parent is None and event.state.generic:
            reason="ambiguous_move"
        if not reason and record.earliest is not None and minute<record.earliest:
            reason="early"
        if not reason and event.state.latest is not None and minute>event.state.latest:
            reason="elapsed"
        if not reason and (event.turn in delivered or _was_seen(ctx,event,available,domain)):
            already.append(event)
            reason="delivered_or_shown"
        if reason:
            blocked[reason]+=1
            block_ids.add(event.turn)
            continue
        _witness(event,mentions.get(event.turn),available)
        repeats=sum(x.due and x.turn!=event.turn and len(x.terms & event.terms)>=3 for x in events)
        event.priority=(event.state.priority+1.4*event.diary_support+min(1.2,repeats*.6)
                        +min(1.5,.5*len(keys(ctx["question"]) & event.terms)))
        reason=_usable(event,record,mode)
        if reason:
            blocked[reason]+=1
            continue
        usable.append(event)
    usable.sort(key=lambda x:(profiles[id(x)].direct,x.priority,x.state.score,x.turn),reverse=True)
    selected=[]
    sent=set()
    for event in usable:
        if any(_same_event(event,x) for x in selected+already):
            blocked["duplicate"]+=1
            continue
        if len(selected)>=(1 if mode=="incidental" else 2):
            blocked["topic_limit"]+=1
            continue
        required=[event.turn]
        if event.parent and event.parent not in delivered:
            required.insert(0,event.parent)
        elif (event.supplement is not None and event.supplement not in delivered|closed|sent|block_ids
              and event.supplement not in inspect and
              (not ctx.get("cost") or ctx["cost"](event.turn)+ctx["cost"](event.supplement)<=ctx.get("remaining",4500))):
            required.append(event.supplement)
        # A moved event can legitimately cite its displaced date as context, but
        # never a withheld, out-of-scope or expired-host source.
        if any(tid in sent|closed or tid not in available for tid in required):
            blocked["dependency_conflict"]+=1
            continue
        if ctx.get("cost") and sum(ctx["cost"](tid) for tid in required)>ctx.get("remaining",4500):
            blocked["budget"]+=1
            continue
        day=event.local.date().isoformat()
        kind=event.state.anchor.kind
        profile=profiles[id(event)]
        group=f"clock:{event.turn}" if len(required)>1 else ""
        for tid in required:
            answer["candidates"].append({"turn":tid,"score":event.state.score,"group":group,
                "reason":"clock_due_"+kind if tid==event.turn else
                  "clock_change_origin" if tid==event.parent else "clock_linked_detail"})
        selected.append(event)
        sent.update(required)
        audit["sources"].append({"turn":event.turn,"required":required,"day":day,"kind":kind,
            "source_time":event.spoken.isoformat(),"observed_time":event.local.isoformat(),
            "shown_key":f"{domain}|{day}|{event.turn}","explicit_reminder":profile.direct,
            "firm":profile.firm,"deadline":profile.deadline,"exact":profile.exact,
            "trusted":profile.trusted,"diary_support":event.diary_support,"priority":round(event.priority,4)})
    audit["suppressed"]=dict(blocked)
    audit["blocked_turns"]=sorted(block_ids-sent)
    audit["triggered"]=bool(selected)
    audit["reason"]="due" if selected else "suppressed"
    return answer
