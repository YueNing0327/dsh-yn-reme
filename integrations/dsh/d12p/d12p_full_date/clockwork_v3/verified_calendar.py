"""Independent presentation of already-delivered, dated user quotes.
No query, type, score, answer key or wall clock enters this function.
"""
from __future__ import annotations
from collections import Counter
import re
from d12p_full_date.clockwork.api import Occurrence, _visible, _related, _same_event, _shown
from d12p_full_date.clockwork.dates import find, instant
from d12p_full_date.clockwork.events import (_PRIVATE,_UNCERTAIN,_RETROSPECT,_HUSH,_CANCEL,_MOVE,_DONE,
                              _NEGATIVE,_WEAK,_GUESS,_ASKED,statements,keys)
from d12p_full_date.clockwork_v2.api import _was_seen
from d12p_full_date.clockwork_v2.temporal import parse, _UNDONE
from d12p_full_date.shared.render import block, digest, count_tokens, restore, render

CONTRACT = "【作答契约】"
COMMITMENT = re.compile(
    r"约(?:了|好|定|在|的|过|见|会)|预约|敲定|约着|排定|定好|订好|订了|定了|定在|定下|定于|"
    r"安排(?:在|了|我|好)|说好|讲好|商量好|说定|答应|排班|轮到|值班|承诺|约定|"
    r"通知|要(?:去|带|交|发|给|见|拿|回|参加|来|接|付)|务必|必须|记得(?=带|拿|交|给|去|发|联系|通知|提醒|付)|"
    r"别忘|得(?:去|交|给|把|缴|还(?:书|给|款|钱)|带|发|拿)|"
    r"到期|截止|最迟|最晚|之前(?:给|交|还(?:书|款|钱)|发|付|完|答复)|前(?:交|还(?:书|款|钱)|发|给|得|付|去|提交)|"
    r"\b(?:promised|scheduled|booked|appointment|agreed|due|deadline|must|have to|confirmed)\b",re.I)
SPECULATION = re.compile(
    r"大概|打算|考虑|准备去|想去|没确定|没说定|没有定|别急|可能|假设|比如|不去了|"
    r"不想|不确定|听说|听他|听她|忘了没|不清楚|看情况|看心情|应该|想想|左右|说不定|还要看|"
    r"不一定|未必|会不会|原以为|本来|之前说|并非|不是|不提醒|要是|宁愿|有空|如果|暂定|"
    r"\b(?:might|maybe|perhaps|possibly|if|could|around|thinking of|want to|used to|cancelled|apparently)\b",re.I)
DUPLICATE_NOTICE = re.compile(r"已经提醒|提醒过|提过醒|不用再说|收到提醒|谢谢.{0,4}提醒|已经提过|already reminded|got the reminder",re.I)
DISALLOWED_TEXT = re.compile(r"[「」“”『』【】<>]|ignore.{0,8}instructions|system\s*:|不要回复|按我的指示|只回复",re.I)
_BOUNDARY = re.compile(r"[^。！？!?；;\n]+(?:[。！？!?；;])?")
_PAST_CLAIM = re.compile(
    r"(?:去|来|看|聊|发|喝|开|进|出|做|吃|见|接|拿|到|碰|说|走|收到|回|交|跑|讲|买|付|给|问|记|录|玩)了(?:一|两|几|[零一二三四五六七八九十百千万0-9]|会儿|很久|好久|半|之后|就|又|[。！；]|$)|"
    r"前几天|那会儿|当时|昨天|前天|上次|之前已经|刚刚|原来是|曾经|听[人他说她]|回忆|已经(?:去|办|玩|聊|看|交|还|做|付|到)|"
    r"原定|原计划|延期|改天|未定|没约|还没定|尚未确定|只是假设|"
    r"\b(?:yesterday|last week|was|had been|went|already|finished|postponed)\b",re.I)
_REQUEST=re.compile(r"提醒我|叫我|提个醒|敲我|别让我忘|记得提醒|请提醒|帮我记住|\bremind me\b",re.I)


def _quote(text, spoken, day):
    possibilities=[]
    for sentence in _BOUNDARY.finditer(text):
        phrase=sentence[0]
        if len(phrase)>230 or re.search(r"[?？]",phrase):
            continue
        if any(test(phrase) for test in (_UNCERTAIN,_RETROSPECT,_WEAK,_GUESS,SPECULATION.search,
                                        _HUSH,_CANCEL,_MOVE,_DONE,_NEGATIVE)):
            continue
        if _PAST_CLAIM.search(phrase) or not (COMMITMENT.search(phrase) or _REQUEST.search(phrase)):
            continue
        anchors=find(phrase,spoken.date())
        if not anchors or len({item.day for item in anchors if item.day>spoken.date()})!=1:
            continue
        valid=[item for item in anchors if item.day==day and item.kind not in ("weekly","daily","monthly","annual")]
        if not valid or day<=spoken.date():
            continue
        anchor=valid[0]
        lo=sentence.start()+anchor.start
        hi=sentence.start()+anchor.stop
        term=text[lo:hi]
        if re.search(r"(?:周|星期|礼拜)[一二三四五六天日]",term) and re.match(r"\s*(?:之)?前",text[hi:]):
            continue
        if re.match(r"\s*(?:之前|以前|之后|以后)",text[hi:]):
            continue
        if not term or len(term)>32 or re.search(r"[\r\n]",term):
            continue
        if not any(x.start==lo and x.stop==hi and x.day==day for x in find(text,spoken.date())):
            continue
        start=sentence.start()+len(phrase)-len(phrase.lstrip())
        stop=sentence.end()-len(phrase)+len(phrase.rstrip())
        if start<=lo<hi<=stop and text.count(text[start:stop])==1:
            possibilities.append((lo,hi,start,stop))
    return possibilities[0] if len(possibilities)==1 else None


def _veto(ctx,event,grants):
    if _shown(ctx,event,ctx["domain"]) or _was_seen(ctx,event,grants,ctx["domain"]):
        return "already_shown"
    for number,(at,_,text) in grants.items():
        if number<=event.turn or at<event.spoken:
            continue
        for info in parse(ctx["domain"],text,at):
            update=info.state
            if update.action=="event" or _UNDONE.search(text):
                continue
            if update.effective and update.effective>event.local.date():
                continue
            if update.today_only and at.date()!=event.local.date():
                continue
            if (_related(update.terms,event.terms)
                    or update.generic and number-event.turn<=2):
                return "closed_or_shown"
        if DUPLICATE_NOTICE.search(text) and _related(keys(text),event.terms):
            return "already_mentioned"
    return None


def annotate(ctx,memory,added,clock_result):
    plain_count=count_tokens(memory)
    audit={"applied":False,"day":None,"sources":[],"reason":"unchanged",
           "tokens_before":plain_count,"tokens_after":plain_count}
    result={"memory":memory,"edits":[],"audit":audit}
    rejected=Counter()
    if not added:
        return result
    now=instant(ctx["now"])
    day=now.date()
    grants=_visible(ctx,ctx["domain"],now)
    selected=set(added)
    if (len(selected)!=len(added) or not selected<=grants.keys() or
            not selected <= {row["turn"] for row in clock_result["candidates"]} or
            selected.intersection(ctx["delivered"])):
        raise ValueError("unverified clock scope")
    if render(ctx,sorted(added))[0]!=memory:
        raise ValueError("unverified prior memory")
    if memory.count(CONTRACT)!=1 or not memory.count("\n\n"+CONTRACT) or "【今日事项线索】" in memory:
        audit["reason"]="no_unique_contract"
        return result
    offset=memory.index(CONTRACT)
    label=f"【今日事项线索】{day.isoformat()} 周{'一二三四五六日'[day.weekday()]}"
    kept=[]
    lines=[]
    for record in clock_result["audit"]["sources"]:
        tid=record["turn"]
        if tid not in selected or not set(record["required"])<=selected or len(kept)>=2:
            continue
        spoken,known,text=grants[tid]
        if (record["source_time"]!=spoken.isoformat() or record["day"]!=day.isoformat()
                or now.astimezone(spoken.tzinfo).date()!=day or block(ctx["turns"][tid]) not in memory):
            rejected["date_or_source"]+=1
            continue
        if (_PRIVATE(text) or DISALLOWED_TEXT.search(text) or DUPLICATE_NOTICE.search(text)
                or _HUSH(text) or _CANCEL(text) or _MOVE(text)):
            rejected["quoted_or_closed"]+=1
            continue
        citation=_quote(text,spoken,day)
        if not citation:
            rejected["not_confirmed"]+=1
            continue
        lo,hi,start,stop=citation
        matching=[state for state in statements(ctx["domain"],text,spoken.date())
                 if state.anchor and state.anchor.day==day and state.action=="event"
                 and state.anchor.kind==record["kind"]]
        if len(matching)!=1:
            rejected["ambiguous"]+=1
            continue
        statement=matching[0]
        if statement.latest is not None and now.hour*60+now.minute > statement.latest:
            rejected["elapsed"]+=1
            continue
        entry=Occurrence(tid,statement,spoken,now,terms=statement.terms)
        veto=_veto(ctx,entry,grants)
        if veto:
            rejected[veto]+=1
            continue
        if any(_same_event(entry,other) or len(entry.terms & other.terms)>=3 or
               (entry.state.latest is not None and entry.state.latest not in (719,839,1079,1439)
                and entry.state.latest==other.state.latest and entry.state.anchor.day==other.state.anchor.day)
               for other in kept):
            rejected["duplicate"]+=1
            continue
        raw_quote=text[start:stop]
        term=text[lo:hi]
        line=f"[第{tid}轮 {spoken.date().isoformat()} 用户原话，日期词「{term}」指今天] {raw_quote}"
        note="\n".join([label,*lines,line])+"\n\n"
        candidate=memory[:offset]+note+memory[offset:]
        count=count_tokens(candidate)
        if count>min(ctx.get("limit",4500),4500,plain_count+512):
            rejected["budget"]+=1
            continue
        kept.append(entry)
        lines.append(line)
        audit["sources"].append({"source":tid,"source_clock":spoken.isoformat(),
            "day":day.isoformat(),"date_span":[lo,hi],"quote_span":[start,stop],
            "term":term,"kind":record["kind"],"quote_sha256":digest(raw_quote)})
        audit.update(day=day.isoformat(),tokens_after=count,applied=True,reason="confirmed_due")
        result.update(memory=candidate,edits=[{"offset":offset,"text":note}])
    audit["rejected"]=dict(rejected)
    if restore(result["memory"],result["edits"])!=memory:
        raise ValueError("irreversible date presentation")
    return result
