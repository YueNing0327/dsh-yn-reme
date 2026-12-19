"""Read-only temporal state verifier for a calendar seed and its visible follow-ups.

A timestamp resolves *when*. A separate proposition has to say *what happened*.
A later status may block a reminder only when the subject is corroborated.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import blake2b
from threading import RLock
import math
import re

from d12p_full_date.clockwork.dates import find, latest_minute, _month, _CLOCK
from d12p_full_date.clockwork.events import _PRIVATE, _UNCERTAIN, _NEGATIVE, _CANCEL, _MOVE, _HUSH, _RETROSPECT, _DONE
from d12p_full_date.clockwork_v2.temporal import (_UNDONE, _HUSH_MORE, _ACK, _REMINDER, _DONE_MORE, _ASSISTANT_CUE,
                                  _extra_dates)


def _compile(source):
    return re.compile(source,re.I)


_NEGATIVE_STATE=_compile(
    r"未曾|还没|尚未|并未|暂未|并没|没来得及|没能|未能|还差|还要|还得|没[有法能]?(?:办|做|弄|搞|交|付|缴|拿|去|发|取消|变|改|提|还|完|收)|"
    r"尚未办结|还不算|未(?:取消|办|交|完成|过期|提醒)|没有(?:取消|完成|提交|改)|不(?:需要|用|会)?(?:取消|改期|延期)|"
    r"别(?:取消|推迟|延后)|不算完成|照常|仍然有效|保持原定|"
    r"\b(?:not yet|not (?:yet )?(?:been )?(?:cancelled|canceled|completed|done|finished|paid|submitted|rescheduled|collected|picked|returned|attended|sent|handled|taken|renewed|delivered|processed)|"
    r"haven['’]?t|hasn['’]?t|hadn['’]?t|didn['’]?t|did not|not able to|unable to|not managed to|"
    r"never (?:got|went|paid|sent|returned|finished)|still need|still pending|not (?:paid|sent|returned)|"
    r"do not cancel|don['’]?t cancel|still on|as planned|not off)\b")
_FUTURE_STATE=_compile(
    r"等到|若是|如果|想要|打算|一旦|万一|假如|准备(?:完成|做好|去|办|交|还)|希望|计划(?:要|去|交|完成)|"
    r"(?:之后|以后|到时|明[天早晚]|后天|下[周月]).{0,9}(?:再|要|会|得|才)?(?:交|做完|完成|办|处理|解决|付|还)|"
    r"(?:要|得|该|能|争取|必须|尽量|请|将|要把|会).{0,10}(?:完成|交完|办完|搞定|处理完|做完|还掉|交掉)|"
    r"\b(?:if|once|when|unless|might|could|maybe|possibly|planning to|going to|will|would|need to|"
    r"have to|must|hope to|thinking of|to be|i['’]ll|we['’]ll|should|supposed to|by tomorrow)\b")
_CLOSE=_compile(
    r"(?:已经|早就|早已|已|刚刚|刚|提前|顺利|终于|都|全部|彻底|全都|都已|处理|办|搞|弄|交|做|完|收|签|付|缴|取|寄|还|送|发|写|买|卖|拿|领|换|预约|预订|归还|提交|交付|支付|转账|兑现|到达|修|上传)"
    r"(?:都|就|给|成功|全部|顺利|正式|处理|办理|完成|交|归还|缴|还|寄|取|付|提交|办|搞|做|退|写|签|发|送|修|补|弄|拿|领)?"
    r"(?:好了|好啦|完了|完啦|完毕|完成|妥了|妥当|清了|清啦|掉了|了结|通过|搞定|搞好了|提交|归还|办理|领取|签收|缴清|结清|已办|结案|交付|到手|解决|结束|完事|到位|办完|支付|付款|执行|处理|收尾|提交成功|办结|完成了|成了|过了|到啦|到了|好[。！!]|完[。！!])|"
    r"(?:完事|完结|了结|办结|办妥|搞定|做完|办好|完成|解决|已办|已交|交完|还清|结束|收工|结清|已付|清零|告一段落|到手|定稿|签收|入账|处理完毕)(?:了|啦|咯|好|了呀|掉了|完毕|一下|[。！!]|$)|"
    r"(?:已|刚|已经|提前|顺利|早就).{0,12}(?:交了|发了|拿了|还了|去了|办了|买了|取了|寄了|交上|拿到|做了|说完|见过|看过|还掉|交掉|付过|取回|取走|接回|买好|递交|寄出|存好|签了|完成|支付|换好|去了趟)|"
    r"\b(?:already|just|successfully|finally|now|have|has|got|had|it['’]s|all|consider it|marked|"
    r"i|we|she|he|was|were|is|been|i['’]ve|wrapped|went|went ahead and)\b.{0,35}"
    r"\b(?:done|completed|complete|over|handled|finished|taken care of|taken|took care of|picked up|"
    r"sorted|dropped off|returned|filed|delivered|sent|paid|submitted|renewed|signed|settled|attended|"
    r"collected|brought|went|went to|confirmed receipt|fulfilled|mailed|handed in|processed|resolved|did it|"
    r"uploaded|paid off|made the payment|checked off|checked in|wrapped up|made it|complete now|all set)\b|"
    r"(?:取回|拿回|领回|带回|送回|拿走|还回|送交)(?:来|去)?了|"
    r"^(?:all set|all done|done|sorted|finished|paid|completed|submitted|returned|handled|resolved|taken care of)\b|"
    r"\b(?:ended up|finished|done) (?:picking up|returning|sending|meeting|paying|submitting|handling|taking care of|filing)|"
    r"\balready (?:have|got) (?:it|them|that)\b")
_CLOSED_MOVE=_compile(
    r"顺延|往后(?:推|挪|延)|往前(?:调|挪)|延期|改在|改[成至到]|改了时间|调[到至]|推迟|延后|推至|换到|移到|改日|另约|"
    r"不必去|不用去|不用交|不用还|不用办|暂时不办|不再办|不去[了啦]|作废|取消|推掉|退了|退订|计划有变|搁置|暂缓|取消掉|"
    r"\b(?:cancel(?:led|ed|lation)?|rescheduled|postponed|delayed|deferred|put off|moved (?:it )?to|"
    r"changed to|pushed back|called off|no longer needed|not happening|not going|won['’]?t (?:attend|go)|"
    r"taken off (?:the |my )?calendar|no longer on|another day|it['’]s off)\b")
_MUTE=_compile(
    r"不再提醒|不需要.{0,4}提醒|先别提|不要再问|别再(?:问|催|念叨)|别重复|不必催|别管|别说|不想(?:听|提|讨论)|"
    r"不用.{0,4}(?:提醒|再提|操心|催|管)|记住了|我记得了|自己记得|自己记着|别老提|别再提|别惦记|停掉提醒|停止提醒|"
    r"\b(?:no need to|don't|don’t|never|do not|stop|skip|mute|no more|hold off on|quit|avoid)\b.{0,24}"
    r"\b(?:bring|bringing|mention|mentioning|ask|asking|remind|reminder|reminders|reminding|alert|notify|ping|nudg\w*)\b")
_ALREADY=_compile(
    r"刚才提醒|收到.{0,6}(?:提醒|通知)|已(?:经)?(?:提示|通知|提醒)|(?:你|刚才|早上).{0,8}(?:说过|提过|讲过|提醒过)|"
    r"提醒过|刚提醒|提了醒|提醒已收|提醒收到了|看到提醒|不用重复|别重复提醒|非常感谢提醒|谢谢你?提醒|"
    r"\b(?:you|i|we|she|he|they|already|got|received|thanks|thank you)\b.{0,35}"
    r"\b(?:reminded|notified|alerted|reminder|reminding|nudge|told me|mentioned it|seen the alert|received the notice)\b")
_ASSISTANT_SENT=_compile(
    r"提醒(?:你|您|一下|一下你)|给你提个醒|别忘了|记得.{0,9}(?:去|交|带|拿|做|发|取|今天|明早)|"
    r"今天.{0,8}(?:有|要|该|得)|到点了|时间到了|你.{0,5}约好|"
    r"\b(?:reminder|friendly reminder|quick heads[- ]up|don['’]?t forget|remember to|time to|"
    r"due today|is today|you have|you need to|today is|keep in mind)\b")
_PROMISE_ONLY=_compile(r"我会|我将|到时提醒|帮你记|明天|后天|下周|到时候|"
                      r"\b(?:will|would|when|tomorrow|next week|i['’]ll|all set for|set a reminder)\b")
_PAST_USE=_compile(
    r"原本|原先|当时|听说|上周|之前那次|记得那次|曾经|回忆|梦里|从前|上次|过去|前几天|前一段|"
    r"(?:去了|聊了|接了|打了|买了|付了|见了|收到了|跑了|写了|拿了|看了|发了|办了|交了|回来了|到了)"
    r"(?:[一二三四五六七八九十零两0-9几半]|很久|很长|整整|差不多|[，。！!]|$)|"
    r"\b(?:last week|previous|yesterday|back then|used to|had a|had an|went to|already met|was on|"
    r"i met|i attended|i finished|i went|we visited|took place)\b")
_FUTURE_COMMIT=_compile(r"约定|说好|答应|定好|定在|订好|预约|已约|约在|承诺|"
                       r"\b(?:scheduled|booked|agreed to|promised|reserved|appointment)\b")
_ANAPHOR=_compile(r"^(?:我|那|这|刚|已经|好|已经|提前|谢谢|都|任务|搞定|办完|事情|不用|别|取消|已)"
                  r"|(?:这事|那件事|这个|那个|这件事|那事|处理好了)|"
                  r"\b(?:it|this|that|that one|the task|the thing|the errand|the issue|"
                  r"the reminder|all set|all done|done|just finished|taken care of)\b")
_CODE=_compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,10}[-_#]?\d{2,}[A-Za-z0-9_-]*|#\w{3,})\b")
_NAMES=_compile(r"(?:小(?!时|组|区|结|型)|老|阿|大(?!会|后|约|概|楼))[\u3400-\u9fff]|[\u3400-\u9fff](?:姐|哥|总|叔|老师|医生|先生|女士|经理|主任|教授)")
_NAME_EN=re.compile(r"\b[A-Z][a-z]{2,}\b")
_MENTION_CN=_compile(r"[\u3400-\u9fff]+|[a-z]{2,}")
_STOP_CN=_compile(
    r"我已经|那件事|这件事|这次|之前|那个|这个|事情|已经|记得|提醒|今天|昨天|明天|时间|上午|下午|早上|"
    r"晚上|要去|开会|需要|记住|好啦|刚才|刚刚|现在|提前|那个|下周|预约|安排|计划|通知|这事|那事|"
    r"了|我|还要|已经|一下|帮我|帮忙|好的|好的吧|没有|不用|刚|约好|约了|约定|今天|用户|"
    r"后天|还有|下个|下礼拜|要在|就要|一起|已经|别忘|最后|最晚|完成|任务|完毕|办妥|搞定|取消|"
    r"延期|处理|单号|编号|不再|别再|已|的|把|到|去|是|请|要|得|还没|改期|改到|现在|那个|后面|"
    r"领到手|弄妥|办妥|领完|取完|都已|弄完|做完|办完|已办|交完|取过|领过|送完|处理完|送达|提交|归还|付款|签收|提前|取回|拿回|领回|带回|送回|拿走|还回|搞完|办结")
_STOP_EN=set("""am an and are as at already appointment conference meeting by booked call cancelled canceled
completed do done due for finished from got had has have he her here his it in is just me my now on of our
out please reminder reminded remind scheduled she the them they their there this that to task today tomorrow
time when will with was were we you your yesterday morning evening afternoon night earlier today next been
monday tuesday wednesday thursday friday saturday sunday month week appeared previously can could would should
thanks thank nudge about another all set everything over still stopping ask stop need later something thing beforehand
them got taken them such another finally sent took care collected submitted finished returned filed paid picked
earlier completed successfully got have done nudge notification alert told know noticed received already""".split())
_MEANINGS = tuple(_compile(expr) for expr in (
    r"还书|还给|归还|还完|还掉|return(?:ed)?|gave back|brought back",
    r"付款|付清|缴费|缴清|交费|转账|交钱|缴纳|支付|支付过|\b(?:pay|paid|payment|settled)\b",
    r"提交|递交|上交|交上|交付|交了|交表|交稿|交材料|\b(?:submit|submitted|filed|file|handed in|upload|uploaded)\b",
    r"取件|取药|拿货|取回|拿到|取到|领到|领取|取走|\b(?:collect|collected|pickup|pick up|picked up|picking up)\b",
    r"寄出|寄给|发给|发送|发出去|发了|寄了|\b(?:send|sent|mail|mailed|posted|post)\b",
    r"开会|会议|例会|会面|见面|面谈|\b(?:meeting|meet|met)\b",
    r"复诊|就诊|复查|看牙|体检|\b(?:dentist|checkup|check-up|follow-up)\b",
    r"接人|接站|接机|送站|送机|\b(?:pickup|pick up|picked up|drop off|dropped off)\b",
    r"打电话|来电|电话|打给|回电|\b(?:call|called|phone|phoned)\b",
    r"续费|续约|续期|续订|\b(?:renew|renewed|renewal)\b",
    r"签字|签约|签名|签了|\b(?:sign|signed|signature)\b",
    r"制作|做完|准备好|写好|写完|拟好|起草|\b(?:write|wrote|written|prepare|prepared|draft|drafted)\b",
))


def _fingerprint(text):
    # Only hashed lexical features live in the memo. Raw utterances stay with the caller.
    clean=text.lower()
    values=set()
    for segment in _MENTION_CN.findall(_STOP_CN.sub(" ",clean)):
        if segment.isascii():
            if segment not in _STOP_EN and len(segment)>2:
                stem=segment[:-1] if len(segment)>4 and segment.endswith("s") else segment
                values.add(hash(stem))
        else:
            values.update(hash(segment[i:i+2]) for i in range(len(segment)-1))
    ids=frozenset(hash(item.lower()) for item in _CODE.findall(text))
    names=set(_NAMES.findall(text))
    names.update(w for w in _NAME_EN.findall(text) if w.lower() not in _STOP_EN and w.lower() not in
                 ("thanks","remind","remember","note","today","tomorrow","please","hello","okay","thank","yes","done","good","already","cancel","just","sorry"))
    return frozenset(values),ids,frozenset(map(hash,names)),frozenset(i for i,m in enumerate(_MEANINGS) if m.search(text))


@dataclass(frozen=True, slots=True)
class Change:
    kind:str
    features:tuple
    refers:bool
    short:bool
    effective:date|None
    day_only:bool


def _change(text, spoken, *, assistant=False):
    text=text.strip()
    # A corrected negative complement names the thing that did not change.
    text=re.split(r"[,，]\s*(?:not (?:the |my |our |your )?|不是|并非)",text,1,flags=re.I)[0]
    if (not text or len(text)>1200 or _PRIVATE(text) or _UNCERTAIN(text)
        or _UNDONE.search(text) or _NEGATIVE(text) or _NEGATIVE_STATE.search(text)
        or re.search(r'["“”「」『』]',text)):
        return None
    if assistant:
        if _PROMISE_ONLY.search(text) or not (_ASSISTANT_CUE.search(text) or _ASSISTANT_SENT.search(text)):
            return None
        kind="assistant_shown"
    elif _ACK.search(text) or _ALREADY.search(text):
        kind="received"
    elif _HUSH(text) or _HUSH_MORE.search(text) or _MUTE.search(text):
        kind="quiet"
    elif _CLOSED_MOVE.search(text) or _MOVE(text):
        kind="postponed_or_cancelled"
    elif _FUTURE_STATE.search(text):
        return None
    elif _DONE(text) or _DONE_MORE.search(text) or _CLOSE.search(text):
        kind="completed"
    else:
        return None
    effective=None
    if re.search(r"下个?月(?:开始|起)|starting next month",text,re.I):
        effective=_month(spoken.date(),1)
    elif re.search(r"下个?周(?:开始|起)|starting next week",text,re.I):
        effective=spoken.date()+timedelta(days=7-spoken.weekday())
    elif re.search(r"(?:开始|起取消|起暂停|starting |as of |effective )",text,re.I):
        later=[a.day for a in find(text,spoken.date()) if a.day>spoken.date()]
        effective=min(later) if later else None
    day_only=bool(assistant or (kind in ("quiet","received") and re.search(r"今天|今日|\btoday\b",text,re.I)))
    return Change(kind,_fingerprint(text),bool(_ANAPHOR.search(text)),len(text)<=64,effective,day_only)


_cache=OrderedDict()
_lock=RLock()


def change(domain,text,spoken,assistant=False):
    if not isinstance(text,str) or not text:
        return None
    key=(domain,spoken.date(),assistant,blake2b(text.encode("utf8"),digest_size=20).digest())
    with _lock:
        if key in _cache:
            return _cache[key]
    result=_change(text,spoken,assistant=assistant)
    with _lock:
        _cache[key]=result
        if len(_cache)>49152:
            _cache.popitem(last=False)
    return result


def _cosine(ctx,left,right):
    vectors=(ctx.get("semantic") or {}).get("turns") or {}
    if left not in vectors or right not in vectors:
        return None
    if left not in ctx["turns"] or right not in ctx["turns"]:
        return None
    a,b=vectors[left],vectors[right]
    try:
        if len(a)!=1024 or len(b)!=1024:
            return None
        raw=float(a@b)
        scale=math.sqrt(float(a@a)*float(b@b))
        return raw/scale if scale>1e-12 and math.isfinite(raw) and math.isfinite(scale) else None
    except (TypeError,ValueError,ArithmeticError):
        return None


def _align(ctx, seed, candidate, root, later, linked, unique):
    a,ids,names,actions=seed
    b,refs,entities,verbs=candidate.features
    if ids and refs and ids.isdisjoint(refs):
        return False
    if names and entities and names.isdisjoint(entities) and not (ids & refs):
        return False
    if candidate.kind=="completed" and actions and verbs and actions.isdisjoint(verbs):
        return False
    if linked or ids & refs:
        return True
    common=a&b
    same_action=bool(actions & verbs)
    shared_name=bool(names&entities)
    # With distant statements, ordinary verbs, pronouns and a weekday are
    # weak identity evidence. Require a subject, an explicit graph edge,
    # a matching identifier or tightly overlapping content with corroboration.
    if later-root>3:
        if common and shared_name and (same_action or len(common)>=2):
            return True
        if (same_action and len(common)>=3 and 2*len(common)>=min(len(a),len(b))
                or len(common)>=5 and 2*len(common)>=min(len(a),len(b))):
            return True
        if not (len(common)>=2 or same_action and common):
            return False
        cosine=_cosine(ctx,root,later) if candidate.kind!="assistant_shown" else None
        return cosine is not None and cosine>=.81
    if len(common)>=2 or (common and (same_action or shared_name or min(len(a),len(b))<=2)):
        return True
    nearby=0<later-root<=3
    if common and nearby and not (verbs and actions and not same_action):
        return True
    if same_action and nearby and unique and not b and not (entities and not names):
        return True
    if candidate.kind in ("completed","received") and candidate.short and nearby and unique and not b and not entities:
        return True
    if candidate.refers and candidate.short and nearby and unique:
        if not b or (not verbs and len(b)<=1 and not entities and not actions):
            return True
    if not candidate.short and not (shared_name or same_action or common):
        return False
    similarity=_cosine(ctx,root,later) if not candidate.kind=="assistant_shown" else None
    if similarity is not None and similarity >= (.70 if common or same_action else .81):
        return True
    return False


def requested_minute(source):
    # An explicit "at nine, remind me" is a different instruction from "remind me
    # about the nine o'clock appointment". An event may be mentioned before it starts.
    trigger=re.search(r"(?:^|[，。,：;；\s]|[天日号])((?:上午|下午|晚上|早上|中午|凌晨)?"
                      r"[零一二两三四五六七八九十0-9]{1,3}(?:[点时](?:半|[0-9]{1,2}分?)?|[:：][0-9]{2}))"
                      r"(?:再|准时|时|的时候|钟|整|请|务必|给我|你){0,3}(?:提醒|叫我|通知我|喊我)|"
                      r"\b(?:at\s+)?(\d{1,2}(?::\d\d)?\s*[ap]\.?m\.?)\s*,?\s*(?:please )?remind me\b",source,re.I)
    if trigger:
        return latest_minute(trigger[1] or trigger[2])
    return None


def inspect_event(ctx,event,grants,changes,links,unique):
    """Return one audit reason and its blocking source. No update can reach into the future."""
    target=event.turn
    source=grants[target][2]
    local_day=event.local.date()
    moment=event.local.hour*60+event.local.minute
    if _PAST_USE.search(source) and not _FUTURE_COMMIT.search(source) and not _REMINDER.search(source):
        # Background sentences can quote an earlier call before a new plan.
        # A past action must govern the dated clause itself, not its preamble.
        anchors=[a for a in find(source,event.spoken.date()) if a.matches(local_day)]
        trailing=[re.split(r"[，。；！？,;!\n]",source[a.stop:],1)[0] for a in anchors]
        if trailing and all(_PAST_USE.search(phrase) for phrase in trailing):
            return "past_narration",target
    if event.state.action=="event" and _CLOSE.search(source) and not (_FUTURE_STATE.search(source) or _NEGATIVE_STATE.search(source)):
        if not _FUTURE_COMMIT.search(source) and not _REMINDER.search(source):
            return "completed_at_source",target
    exact=requested_minute(source)
    if exact is not None and moment<exact:
        return "explicit_trigger_not_yet",target
    signature=_fingerprint(source)
    for tid,at,item in reversed(changes):
        if tid<=target or at<event.spoken:
            continue
        if item.effective and item.effective>local_day:
            continue
        if item.day_only and at.astimezone(event.local.tzinfo).date()!=local_day:
            continue
        if event.state.anchor.kind in ("daily","weekly","monthly","annual") and item.kind in ("completed","received"):
            if at.astimezone(event.local.tzinfo).date()!=local_day:
                continue
        linked=any(number==tid for number,_ in links.get(target,()))
        if _align(ctx,signature,item,target,tid,linked,unique):
            return item.kind,tid
    return None,None
