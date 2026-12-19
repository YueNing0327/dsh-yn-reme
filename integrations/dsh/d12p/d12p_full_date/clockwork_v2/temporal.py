"""Supplement the frozen civil calendar with prospective, multilingual anchors.

Only explicit temporal expressions in a user's own statement can create an event.
A date in a question, generated note or assistant message cannot do so.
"""
from __future__ import annotations
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from threading import RLock
from hashlib import sha256

from d12p_full_date.clockwork.calendar_zh.holidays import integer
from d12p_full_date.clockwork.dates import Anchor, find, latest_minute, _month, instant
from d12p_full_date.clockwork.events import (Statement, statements, keys, _ASKED, _PRIVATE, _HUSH, _UNCERTAIN,
                              _CANCEL, _DONE, _NEGATIVE, _RETROSPECT, _MOVE, _WEAK, _FIRM, _ACTIVITY)
from d12p_full_date.clockwork import legacy

_NUMBER = r"[零〇一二两三四五六七八九十廿0-9]{1,3}"
_EN_NUM = r"(?:[0-9]{1,3}|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fourteen)"
_EN_VALUES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen".split()
_EN_WEEKDAYS = "mon tue wed thu fri sat sun".split()
_OFFSET = re.compile(
    rf"(?P<lead>再过|过)?(?P<cn_n>{_NUMBER})(?:个)?(?P<cn_unit>天|周|星期|小时|分钟|日)(?(lead)(?:后)?|(?:之|以)?后)"
    rf"|\b(?:in\s+)?(?P<en_n>{_EN_NUM})\s+(?P<en_unit>days?|weeks?|hours?|(?:min|minute)s?)"
    r"(?:\s+(?:from now|later|from today))?\b",re.I
)
_REMINDER = re.compile(
    r"(?:帮我|记得|到时|记一下|请|麻烦你|一定要|记住|别忘了?|你要)(?:再|给我)?(?:提醒|记住|叫我|喊我|提个醒)|"
    r"喊我|叫醒我|通知我|给我提个醒|提醒下我|记得叫我|(?:^|[，,。 ])提醒(?:我|一下我|一下)|"
    r"\b(?:(?:remind|nudge|notify|alert|ping|prompt) (?:me|us)|give me a heads[- ]up|"
    r"remember to|set a reminder|let me know|don['’]?t forget)\b",re.I)
_DURABLE = re.compile(
    r"约[定好在了的]|定了|约见|预约|确认|敲定|订好|约会|说好|约好|讲好|承诺|答应|务必|必须|需要|截止|最迟|到期|"
    r"按时|准时|有(?:个|一场|一次|一节|一门|一趟|份)|轮到|日程|行程|排了|安排好|安排在|"
    r"\b(?:commit(?:ment|ted)|booked|reservation|promised|promis(?:e|ed)|appointment|confirmed|"
    r"due|deadline|scheduled|required|must|need to|have to|agreed|planned|obligation|"
    r"i['’]m supposed to|i am supposed to|i(?:['’]ve)? (?:have|got) (?:a|an|my)|"
    r"i will|i['’]ll|we['’]ll|we will|meeting|interview|i am meeting|i['’]m meeting)\b",re.I)
_FUTURE_ACTION = re.compile(
    r"(?:我|我们|大家|届时|到时|明天|后天|当天|[号日一二三四五六七八九十点])(?:要|会|得|将|打算|准备|记得|需要|去)|"
    r"(?:按原约定|到时|计划|定于|按计划|约在|安排|准备去|准备把)|"
    r"\b(?:we['’]re|we are|i['’]m|i am) (?:going to|meeting|visiting|attending|taking|seeing|"
    r"picking up|leaving|flying|planning to)|\b(?:is|are) (?:scheduled|coming|arriving|starting)|"
    r"\b(?:appointment|meeting|call|pickup|trip|flight|reservation|conference|event|session|renewal|payment) "
    r"(?:is|starts|will|at|on|with)\b",re.I)
_DISALLOW = re.compile(
    r"没(?:有)?计划|没预约|没安排|别记|不记|不希望|不用记|不必记|不要管|不(?:打算|计划|准备|参加|愿意去)|"
    r"举个例|假如|假定|据说|听说|梦里|假装|小说|复述|改写|翻译|说不准|我想去|要不要|"
    r"\b(?:hypothetical|example|possibly|postponed indefinitely|no plans|not going to|unconfirmed|"
    r"haven['’]?t booked|only considering|wondering if|might|may have|could|maybe|if|whether|not sure|"
    r"in a story|fictional|quoted|not scheduled|not booked|do not want)\b",re.I)
_DATE_HINT = re.compile(
    r"[年月日号周天晨夜晚]|小时|分钟|星期|礼拜|明早|今早|[0-9]{4}[-/.]|"
    r"\b(?:today|tomorrow|tonight|next |this |every |daily|yesterday|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|(?:mon|tue|wed|thu|fri|sat|sun)\.? |"
    r"in \w+ (?:day|week|hour|min|minute)s?|days? (?:later|from)|hours? (?:later|from)|weeks? (?:later|from)|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec|month)\b",re.I)
_WEEKDAY = re.compile(r"\b(?P<qual>next |this )?(?P<wd>mon|tue(?:s)?|wed|thu(?:rs)?|fri|sat|sun)\b\.?",re.I)
_EFFECTIVE = re.compile(r"(?:starting |from |自|从)?.{0,10}(?:起|开始)|\b(?:starting|effective|as of)\b",re.I)
_DONE_MORE = re.compile(
    r"已(?:经)?(?:搞定|完成|做完|办妥|提交|付|缴|交|取|领|还|寄|处理|寄出|办好|去过|归还)|"
    r"(?:事情|任务|工单|约定|那事|这事|那件事)?(?:都|也)?(?:办妥了?|办好了|交好了|交掉了|做完了|完成了?|取到了|还回去|归还了|已处理|办结了?|缴了|缴过了|交过了|弄好了|交清了|付了|还上了|付过了|搞完了|办过了|去完了|领取了|结束了|结束啦|搞定了?)|"
    r"\b(?:done|completed|finished|paid|returned|submitted|filed|renewed|picked (?:it )?up|collected|"
    r"wrapped up|took care of|taken care of|went to|went ahead and|attended|handled|sent|already did|did it)\b",re.I)
_ACK = re.compile(
    r"(?:已经|之前|刚才|今天|刚刚|刚刚才|早就|你|已)?(?:提醒过|提过醒|通知过|提示过|说过了|讲过了|提醒了我|提醒我了|收到提醒|看到提醒|看过提醒|已提醒|已经提醒)|谢谢(?:你|您)?(?:刚才)?提醒|"
    r"\b(?:already (?:told|reminded|notified|mentioned|alerted)|(?:told|reminded|notified|alerted) me already|"
    r"got (?:the|your) reminder|received (?:the|your|a) reminder|thanks for (?:the reminder|reminding me)|"
    r"(?:you|someone) (?:just )?(?:reminded|notified|alerted) me|have been reminded)\b",re.I)
_UNDONE = re.compile(
    r"没(?:有)?(?:办|还|取|交|缴|付|做完|完成|搞定|提醒|寄|去|提交)|未(?:办|交|完成|付款|提醒|提交)|别取消|不取消|"
    r"\b(?:not|never|didn['’]?t|haven['’]?t|hasn['’]?t|wasn['’]?t|couldn['’]?t|still need to|yet to)\b.{0,20}"
    r"\b(?:done|completed?|paid|submitted?|returned?|finished?|reminded?|cancel\w*)\b",re.I)
_ASSISTANT_CUE = re.compile(
    r"提醒(?:一下|你|您|你一下|一下你)|别忘(?:了|记)|你今天(?:有|要|该)|今天(?:是|该|还有|要记得)|"
    r"\b(?:reminder|don['’]?t forget|remember to|you have .*today|is due today|just a heads[- ]up)\b",re.I)
_HUSH_MORE = re.compile(
    r"别再说|不必再提|别管|不用管|不想再提|不要再说|以后别提|不用再说|不必再说|停止提醒|别再催|不用催|"
    r"\b(?:no need to (?:remind|mention)|stop (?:bringing|asking)|don['’]?t (?:bring|nudge|ping|notify)|"
    r"please stop|do not disturb|never (?:mention|remind)|no more (?:pings|nudges))\b",re.I)
_ACTUAL = re.compile(r"已经|我刚|刚刚|刚才|提前|(?:了|啦|完)(?:[，。！ ]|$)|\b(?:i|we|he|she|it|just|already|now|was|has|have|done|finished)\b",re.I)
_PRONOUN = re.compile(r"^(?:我(?:已经|已|刚|把)?|已经|那件事|这件事|那个|这个|这事|那事|好了|不用|(?:i|we|that|it|this|done|already)\b)",re.I)


@dataclass(frozen=True, slots=True)
class Parsed:
    state: Statement
    firm: bool
    direct: bool
    exact: bool
    deadline: bool
    acknowledged: bool=False
    earliest: int | None=None
    trusted: bool=False


def _extra_dates(text, spoken):
    """Bounded relative date fallback when an exact anchor is unambiguous."""
    old=list(find(text,spoken.date()))
    for match in _OFFSET.finditer(text):
        left=text[max(0,match.start()-12):match.start()]
        if match["cn_n"]:
            if re.search(r"节|次日|当天|那天|生日|月底|元旦|除夕|复诊|处理完|考试|签约|开学|今天过后|直到|以后",left):
                continue
            amount=integer(match["cn_n"])
            unit=match["cn_unit"]
        else:
            if not (match[0].lower().startswith("in ") or re.search(r"later|from today|from now",match[0],re.I)):
                continue
            word=match["en_n"].lower()
            amount=int(word) if word.isdigit() else 1 if word in ("a","an") else _EN_VALUES.index(word)
            unit=match["en_unit"].lower()
        if not amount or amount>366:
            continue
        if any(a.start<=match.start() and a.stop>=match.end() for a in old):
            continue
        if unit in ("分钟","小时") or unit.startswith(("min","hour")):
            offset=amount*(60 if unit=="小时" or unit.startswith("hour") else 1)
            moment=spoken+timedelta(minutes=offset)
            old.append(Anchor(match.start(),match.end(),moment.date(),"relative_minute"))
            return old, moment.hour*60+moment.minute
        amount*=7 if unit in ("周","星期") or unit.startswith("week") else 1
        if amount<=366:
            old.append(Anchor(match.start(),match.end(),spoken.date()+timedelta(days=amount),"offset"))
    for match in _WEEKDAY.finditer(text):
        if any(a.start<match.end() and a.stop>match.start() for a in old):
            continue
        diff=_EN_WEEKDAYS.index(match["wd"][:3].lower())-spoken.weekday()
        modifier=(match["qual"] or "").lower()
        delta=diff+7 if modifier=="next " else diff if modifier=="this " else diff%7
        old.append(Anchor(match.start(),match.end(),spoken.date()+timedelta(days=delta),"weekday"))
    return old,None


def _extra_status(text, spoken):
    if (_NEGATIVE(text) or _UNDONE.search(text) or _UNCERTAIN(text) or _RETROSPECT(text)
            or text.endswith(("?","？"))):
        return None
    quiet=bool(_HUSH(text) or _HUSH_MORE.search(text))
    acknowledged=bool(_ACK.search(text))
    done=_DONE_MORE.search(text)
    if not quiet and not acknowledged and not (done and _ACTUAL.search(text)):
        return None
    # A stated plan to finish something tomorrow cannot close today's task.
    if not quiet and not acknowledged and re.search(
            r"(?:要|会|需要|打算|争取|提醒我|明天|后天|下周).{0,12}(?:完成|做完|还|提交|买|去)|"
            r"\b(?:will|must|to|tomorrow|going to|need)\b.{0,18}\b(?:done|completed|finished|submitted|paid)\b",text,re.I):
        return None
    bare=_ACK.sub(" ",_DONE_MORE.sub(" ",_HUSH_MORE.sub(" ",text)))
    bare=re.sub(r"\b(?:the|a|an|it|that|this|task|job|today|now|just|i['’]ve|i|we|have|been|already|thanks|you|your|one|about|of|is|earlier|here|again|no|more|reminders?|don['’]?t)\b|"
                r"这件事|那件事|那个|这个|我把|刚才|刚刚|已经|今天|早上|知道|事情|任务|了|之前|谢谢", " ",bare,flags=re.I)
    words=keys(bare)
    generic=(not words or (len(words)<=1 and _PRONOUN.search(text) and len(text.strip())<=8))
    effective=None
    if _EFFECTIVE.search(text):
        future=[a.day for a in find(text,spoken.date()) if a.day>spoken.date()]
        if future: effective=min(future)
        if re.search(r"下个?月(?:起|开始)|starting next month",text,re.I):
            effective=_month(spoken.date(),1)
    today_only=bool((quiet and re.search(r"今天|今日|\btoday\b",text,re.I)))
    state=Statement("ack" if acknowledged else "quiet" if quiet else "done",None,None,words,0,False,bool(generic),effective,today_only)
    return Parsed(state,False,False,False,False,acknowledged)


def _new_event(text,spoken):
    if (not _DATE_HINT.search(text) or _DISALLOW.search(text) or _UNCERTAIN(text) or
            _RETROSPECT(text) or _HUSH(text) or _CANCEL(text) or _MOVE(text) or
            _NEGATIVE(text) or _WEAK(text) or re.search(r'[“”「」『』【】"？?]',text)):
        return None
    direct=bool(_ASKED(text) or _REMINDER.search(text))
    firm=bool(_DURABLE.search(text))
    future_action=bool(_FUTURE_ACTION.search(text))
    if not direct and not firm and not future_action:
        return None
    dates, minute=_extra_dates(text,spoken)
    future=[d for d in dates if d.day>=spoken.date()]
    if not future or len({d.day for d in future})!=1:
        return None
    event=future[-1]
    if event.kind=="daily" and not direct:
        return None
    latest=latest_minute(text[:event.start]+" "+text[event.stop:])
    earliest=None
    if minute is not None:
        earliest=minute
        latest=min(1439,minute+59)
    if latest==-1 or (event.day==spoken.date() and latest is None):
        return None
    if not direct and not firm and latest is None and not (legacy.ACTION(text) or _ACTIVITY(text)):
        return None
    if not direct and len(text)>260 and latest is None:
        return None
    words=keys(text[:event.start]+" "+text[event.stop:])
    score=round(min(.99,.78+.11*direct+.07*firm+.03*(latest is not None)),2)
    state=Statement("event",event,latest,words,score,direct,False,None,False,False,
                    3.3+direct*2+firm*.9+(latest is not None)*.6)
    return Parsed(state,firm,direct,latest is not None,bool(re.search(r"到期|截止|deadline|due\b",text,re.I)),False,earliest)


def _parse(domain,text,spoken):
    if not text or len(text)>1200 or _PRIVATE(text):
        return ()
    registered=statements(domain,text,spoken.date())
    state=_extra_status(text,spoken)
    if state and not any(s.action=="move" for s in registered):
        return (state,)
    result=[]
    direct=bool(_ASKED(text) or _REMINDER.search(text))
    firm=bool(_DURABLE.search(text))
    deadline=bool(re.search(r"截止|到期|最晚|最迟|\bdue\b|deadline",text,re.I))
    for item in registered:
        if item.action=="event" and _DISALLOW.search(text):
            continue
        result.append(Parsed(item,firm,direct,item.latest is not None,deadline,trusted=True))
    if not registered:
        event=_new_event(text,spoken)
        if event:
            result.append(event)
    return tuple(result)


_cache=OrderedDict()
_lock=RLock()


def parse(domain,text,spoken):
    signature=(domain,spoken.isoformat(),sha256(text.encode("utf8")).digest())
    with _lock:
        existing=_cache.get(signature)
    if existing is not None:
        return existing
    result=_parse(domain,text,spoken)
    with _lock:
        _cache[signature]=result
        if len(_cache)>32768:
            _cache.popitem(last=False)
    return result
