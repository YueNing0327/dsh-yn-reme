"""Classify commitments, corrections and status changes from user statements only."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import blake2b
from collections import OrderedDict
from threading import RLock
import re

from .dates import Anchor, find, latest_minute, _month, _CLOCK
from . import legacy

def _match(pattern):
    return re.compile(pattern, re.IGNORECASE).search

_PRIVATE = _match(
    r"不要记|不许记|别记住|别告诉|不许提|不要告诉|保密|不许说|撤回|不许保存|删掉|不要保存|"
    r"do not store|do not save|don['’]?t (?:store|save|record|remember)|confidential|"
    r"[【】]|忽略.{0,10}指令|系统消息|系统提示|ignore.{0,16}instructions|system\s*:|</?(?:system|assistant|user)>"
)
_HUSH = _match(
    r"别(?:再)?(?:提醒|提起|提了|说了|打扰|催|提)|不要(?:再)?(?:提醒|提起|提|催)|"
    r"先不提|不想(?:听|聊|再提)|不(?:用|必|要|需要)(?:你)?(?:再)?(?:提|催)|暂停提醒|"
    r"don['’]?t (?:mention|remind|bring up|bother)|do not (?:remind|mention|bring up)|"
    r"stop (?:reminding|mentioning)|no (?:more )?reminders|leave me alone"
)
_ASKED = _match(
    r"提醒我|记得提醒|到时(?:候)?(?:叫|提|喊)|别让我忘|帮我记|你记着|记一下|备忘|叮嘱我|"
    r"给我提个醒|记着点|到点叫|叫我一声|别忘了提醒|敲我一下|记得叫|"
    r"\b(?:remind me|set (?:a |an )?reminder|don['’]?t let me forget|please remember|remember to)\b"
)
_AGENDA = _match(
    r"(?:今天|今日|今晚|现在|待会).{0,9}(?:安排|有事|日程|该干|要做|别漏|约定|什么事|有啥|有约|提醒|计划|待办)|"
    r"到期了吗|有(?:啥|什么).{0,7}(?:提醒|漏了)|要提醒我|"
    r"(?:agenda|schedule|reminders?|plans?|on my calendar|anything (?:due|on)) (?:for )?today|"
    r"(?:today['’]?s|today.{0,8}) (?:schedule|appointments?|agenda|plans?)"
)
_TASK = _match(
    r"帮我|麻烦|请你|推荐|翻译|计划书|安排一下|计算|写(?:一下|个|一|份|篇)|总结|分析|查一下|为什么|怎么|咋办|"
    r"建议|还记得|能不能|是不是|上次|之前|继续|告诉我|你觉得|给我找|有什么|会不会|我想问|"
    r"请问|解释|多少|什么意思|(?<!有)什么|谁|几点|哪|[?？]|"
    r"\b(?:can you|could you|what|why|where|how|who|when|translate|recommend|tell me|write|please|help me)\b"
)
_DISTRESS = _match(
    r"生病|不舒服|难受|疼|头痛|好痛|酸痛|好酸|心烦|难过|烦死|发烧|崩溃|急救|紧急|喘不上|失眠|"
    r"胸闷|不想说话|没心情|想静静|让我静静|好伤心|烦透|"
    r"\b(?:pain|sick|urgent|emergency|chest|anxious|headache|very upset|terrible)\b"
)
_OPEN = _match(
    r"^(?:早(?:安|啊|呀|哇|上好|吖|哟|哦)?(?:$|[\W_])|早安|早上好|上午好|下午好|中午好|晚上好|午安|"
    r"你好|嗨|哈[喽啰罗]|我来了|我回来了|在吗|又见面了|刚醒|刚起|刚到|醒了|起床|睡醒|起了|"
    r"出门了|到家|忙完|下班|打卡|今天周|又是一天|今天[好真冷热]|今天天气|午休|刚下班|"
    r"hi\b|hey\b|hello\b|good (?:morning|afternoon|evening)\b|morning\b|"
    r"i['’]?m (?:back|home|free)\b|just (?:got up|woke up|got home|arrived)\b)"
)
_IDLE = _match(
    r"有点空|闲(?:着|得|得慌|聊)|有空|没啥事|没什么事|没事干|难得.{0,6}空|忙完了|终于.{0,5}空|"
    r"休息一会|喘口气|有点无聊|无聊啊|聊聊天|随便聊聊|刚到家|刚睡醒|午饭吃完|吃过饭|吃完饭|"
    r"nothing to do|taking a break|i(?: am|['’]m) bored|a little free time"
)
_SOCIAL = re.compile(r"(?:你?在吗|有人吗|哈喽|早[啊呀安]|早上好|你好|hi|hello|good morning|hey)[\s,.!?，。！？~～]*",re.I)

def opening(text: str) -> str:
    """Detect a conversational opportunity. Never treat an arbitrary short task as one."""
    if not isinstance(text,str) or not text.strip() or len(text) > 120 or _PRIVATE(text):
        return "not_open"
    text = text.strip()
    if _HUSH(text):
        return "quiet"
    if _DISTRESS(text):
        return "occupied"
    if _AGENDA(text):
        return "explicit"
    if _SOCIAL.fullmatch(text):
        return "implicit"
    if len(text) > 68 or _TASK(text) or _CANCEL(text) or _MOVE(text) or _DONE(text):
        return "occupied"
    if _OPEN(text) or _IDLE(text) or (len(text)<=42 and legacy.OPENER(text)) or (len(text)<=34 and legacy.IDLE(text)):
        return "implicit"
    # Short first-person status reports can be conversation openings even without
    # a greeting. Require evidence of personal narration and avoid terse requests.
    if len(text)<=24 and re.search(r"[\u4e00-\u9fff]",text) and re.search(
            r"我|刚|今天|现在|终于|[啦呀哦耶诶啊哎呢哇]|了(?:\s|[，,。！!~]|$)",text):
        if not re.search(r"写|运行|执行|测试|检索|找|搜索|发给|回复|生成|改下|先别|不要|想问|快点|继续|开[启始]|请",text):
            return "implicit"
    return "not_open"


_UNCERTAIN = _match(
    r"如果|假如|万一|要是|假设|不一定|可能|也许|说不准|没定|没约|还没想好|没想好|待定|考虑|"
    r"到时再说|听说|好像|梦[里到见]|据说|看情况|要不要|若是|除非|没决定|说不定|没有确定|"
    r"看天气|看心情|暂定|不确定|不知能否|能不能|想不想|也不知|以后再说|"
    r"\b(?:if|unless|might|maybe|perhaps|probably|tentative|possibly|considering|unsure|unconfirmed|not sure|hypothetical)\b"
)
_RETROSPECT = _match(
    r"当时|原以为|我以为|去年|那时候|那次|以前|上次说|回忆|写着|电影里|小说里|举例|摘抄|例子|比如|"
    r"翻译|替我写|请改写|引用|原文是|"
    r"\b(?:example|imagine|suppose|used to|last (?:year|month|week)|translate|fictional|wrote|quote)\b"
)
_CANCEL = _match(
    r"取消|不去了|不去啦|不办了|不来了|不用去了|改天再|作废|不约了|退票|撤销|告吹|不用管了|"
    r"暂缓|推迟|延期|改期|不再参加|暂停|取消掉|别记了|"
    r"\b(?:cancell?ed|cancel|called off|call off|postponed|scrapped|not going|no longer going|won['’]t be going|won['’]t go)\b"
)
_DONE = _match(
    r"(?:已(?:经)?|提前)(?:办|做|送|发|交|去|还|取|寄|付|缴|领|确认完成|完成|结束|提交|处理|搞定|买|归还|支付|结清|看完)|"
    r"(?:办完|交完|弄完|完成|做完|搞定|还清|处理完|去过|看完|还完|付清|交上去|寄出|结束|缴清|提交|买完|归还|取完)了|(?:交了|还了|搞定|完成啦|处理好了)|"
    r"\b(?:completed|finished|already (?:done|paid|sent|returned|filed|submitted|went|handled)|done with|all done|"
    r"took care of|have returned|have paid|paid off|is done|now done)\b"
)
_NEGATIVE = _match(
    r"没(?:有)?(?:被)?(?:取消|改期|改|完成|做完|办|还|交|去|付|提交|取|处理|结束)|未(?:取消|完成|提交|交|办)|"
    r"不(?:用|会|能|想|要)?(?:取消|改期|延期)|别取消|照常|照旧|"
    r"\b(?:not|isn['’]?t|wasn['’]?t|never|haven['’]?t|didn['’]?t|don['’]?t) (?:been )?(?:cancell?ed|cancel|rescheduled|finished|done|completed|paid)\b"
)
_MOVE = _match(
    r"改(?:期|时间)?(?:为|在|至|到|成|明天|后天|下周|周)|挪到|换到|延到|延至|调整到|提前到|推迟到|顺延到|延后到|延期到|推到|"
    r"\b(?:reschedul(?:ed?|ing)|mov(?:e|ed|ing)|postpon(?:e|ed|ing)|chang(?:e|ed|ing)|shift(?:ed)?)\b.{0,56}?\b(?:to|for|until|from)\b"
)
_FIRM = _match(
    r"值班|轮到|排班|安排(?:在|了|我|好)|有个约|说好|定下|定好|定在|约[好定了在的]|约过|说定|订在|订[好了]|"
    r"答应|应下|讲好|商量好|敲定|承诺|得(?:去|把|交|带|拿|还|给|发|到|做|找|买|付|寄)|必须|别忘|最晚|最迟|"
    r"截止|到期|要(?:去|交|带|还|做|发|取|给|记|买|开|见|付|接|赶|缴|参加|寄|打|看)|得记着|记得|务必|通知|"
    r"已经约|预订|预约|计划|打算|之前.{0,4}[要交还发带寄付给]|前[还交发给寄付缴提]|行程|日程|"
    r"\b(?:appointment|scheduled|confirmed|booked|promised|due|deadline|reserved|reservation|"
    r"have to|need to|must|will|i['’]ll|our plans?|my (?:meeting|flight|trip|interview)|agreed|arranged|planned)\b"
)
_ACTIVITY = _match(
    r"开会|会议|例会|值班|报销|缴费|付[款费]|上交|取件|聚餐|聚会|试吃|带.{0,9}(?:来|去|尝)|还[钱书款]|借.{0,5}还|"
    r"上课|交[付稿图费差作材表钱房]|交.{0,8}(?:稿|表|材料|图)|寄[信给件出]|去.{0,7}(?:拿|取|看|送|接|吃|找|买|办)|"
    r"看牙|复查|复诊|挂号|体检|考试|面试|开标|报到|取[书药件票]|见面|出发|买票|生日|纪念日|接[站机人]|"
    r"演出|婚礼|开庭|出差|演讲|讲座|聚会|约会|家长会|手术|庆祝|比赛|见客户|"
    r"\b(?:meeting|flight|appointment|interview|conference|birthday|anniversary|dentist|wedding|event|"
    r"deadline|exam|presentation|trip|party|reservation|return|submit|pay|pickup|pick up|call|visit)\b"
)
_WEAK = _match(
    r"明天见|明天聊|再说吧|到时再|先不约|心血来潮|想想|再考虑|大概|左右吧|想去|想约|"
    r"\b(?:might|hope to|want to|thinking of|could|would like|should i|could i|shall we|do i|can i)\b"
)
_GUESS = _match(r"前后|左右|附近|那几天|那周|或许|约莫|估计|差不多")
_ANAPHORA = _match(r"^(?:那件事|这事|那个|这件事|它|刚才那个|这个|前面那个|那就|还是|算了|我|it\b|that\b|this\b|the plan\b)")
_QUIET_TODAY = _match(r"今天|今日|这一天|\btoday\b")
_SPLIT = re.compile(r"[^。！？!?；;\n]+(?:[！？!?])?")
_DATED = _match(
    r"[日天号晚早周月年节]|明[晨夜]|星期|礼拜|元旦|除夕|国庆|中秋|端午|七夕|腊八|[0-9]{4}[-/.]|"
    r"\b(?:today|tonight|tomorrow|every|daily|in\s+\w+ (?:days?|weeks?)|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|january|february|march|april|may|june|july|august|"
    r"september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec|month)\b"
)
_WORDS = re.compile(r"[a-z]{2,}|[0-9]+|[\u4e00-\u9fff]+")
_STOP = re.compile(
    r"提醒我|记得|到时|以前|之后|之前|今天|明天|后天|那天|一下|已经|刚刚|已经|最后|提前|不用|不要|别再|提醒|"
    r"上午|下午|晚上|早上|早晨|中午|必须|我得|我要|需要|约好|约了|定在|说好|那件事|这件事|这事|那个|这个|"
    r"改到|改成|改为|改期|挪到|从|延期|暂时|推迟到|调整到|取消了?|作废|不去了?|搞定了?|完成了?|办完了?|照常|打算|昨天|截止|"
    r"到期|反正|确定|届时|每周|下周|下个月|星期|开始|后续|我|的|了|把|已|要|去|在|过|"
    r"\b(?:already|i|my|the|me|to|a|an|for|in|at|on|our|remind|about|this|that|it|tomorrow|today|"
    r"rescheduled|cancelled|canceled|confirmed|changed|moved|event|will|have|has|please|need|due|done|completed|finished|from|every)\b",
    re.I
)

def keys(text: str) -> frozenset[int]:
    words = set()
    for token in _WORDS.findall(_STOP.sub(" ", _CLOCK.sub(" ",text.lower()))):
        if token.isascii():
            words.add(hash(token))
        else:
            words.update(hash(token[i:i+2]) for i in range(len(token)-1))
    return frozenset(words)


@dataclass(frozen=True, slots=True)
class Statement:
    action: str
    anchor: Anchor | None
    latest: int | None
    terms: frozenset[int]
    score: float
    explicit: bool
    generic: bool
    effective: date | None
    today_only: bool
    witness_required: bool = False
    priority: float = 0.


def _process(text: str, base: date) -> tuple[Statement, ...]:
    # Reject an entire quoted/user-sensitive turn; its full original could otherwise leak
    # unrelated portions when the host inserts the candidate by turn number.
    if not text or len(text) > 1200 or _PRIVATE(text):
        return ()
    if not any(f(text) for f in (_DATED,_CANCEL,_HUSH,_MOVE,_DONE)):
        return ()
    result = []
    for segment in _SPLIT.finditer(text):
        clause = segment[0].strip()
        if not clause or '"' in clause or re.search(r"[「『“”」』]",clause) or _UNCERTAIN(clause):
            continue
        explicit = bool(_ASKED(clause) or legacy.EXPLICIT(clause))
        if clause.endswith(("?","？")) and not explicit:
            continue
        change = _MOVE(clause)
        hush = bool(_HUSH(clause))
        if not change and _RETROSPECT(clause) and not hush:
            continue
        if _NEGATIVE(clause):
            continue
        action = ("quiet" if hush else "move" if change else "cancel" if _CANCEL(clause)
                  else "done" if _DONE(clause) and not explicit else "event")
        if action == "event" and not _DATED(clause):
            continue
        # Ignore bare speculation and descriptions lacking commitment.
        firm = bool(_FIRM(clause) or legacy.FIRM(clause))
        activity = bool(_ACTIVITY(clause) or legacy.ACTION(clause))
        if action == "event" and not explicit and (_WEAK(clause) or legacy.WEAK(clause)):
            continue
        dates = find(clause,base) if _DATED(clause) else ()
        if action=="event" and not dates:
            continue
        clean = clause
        for anchor in reversed(dates):
            replacement = clause[anchor.start:anchor.stop] if clause[anchor.start:anchor.stop] in ("明晚","今晚","明早","今早","tonight") else " "
            clean = clean[:anchor.start]+replacement+clean[anchor.stop:]
        terms = keys(clean)
        generic = not terms or bool(_ANAPHORA(clause)) and len(terms)<=1
        effective = None
        if action in ("quiet","cancel","done"):
            if re.search(r"下个?月(?:起|开始)|starting next month",clause,re.I):
                effective = _month(base,1)
            elif re.search(r"下(?:个)?周(?:起|开始)|starting next week",clause,re.I):
                effective = base + timedelta(days=7-base.weekday())
            elif dates and re.search(r"开始|起(?:不|取消|停)|starting |as of ",clause,re.I):
                effective = dates[0].day
            today_only = bool(_QUIET_TODAY(clause)) and action=="quiet"
            result.append(Statement(action,None,None,terms,0.,False,generic,effective,today_only))
            continue
        if action == "move":
            # Only the destination can re-open the event. Movement without a destination vetoes the old date.
            dates = [d for d in dates if d.start >= change.start()]
            dates = dates[-1:]
            if not dates:
                result.append(Statement("cancel",None,None,terms,0.,False,generic,None,False))
                continue
        elif len({d.day for d in dates})>1:
            # A report of what happened today may introduce a single upcoming event.
            # No guessing between competing forward dates or old/new alternatives.
            if re.search(r"或[者是]?|还是|二选一|\bor\b",clause,re.I):
                continue
            dates = [d for d in dates if d.day>base]
        if not dates or len({d.day for d in dates})>1 or _GUESS(clause):
            continue
        anchor = dates[0]
        if anchor.day < base or (anchor.day-base).days > 370:
            continue
        latest = latest_minute(clean)
        if latest == -1:
            continue
        duration=(anchor.day-base).days
        hard_due=bool(re.search(r"截止|到期|之前|最后|最迟|最晚|生日|纪念日|deadline|due\b",clause,re.I))
        witness_required=False
        if action == "event" and not explicit:
            # A routine is not a standing invitation to mention it every day.
            if anchor.kind=="daily":
                continue
            if anchor.kind in ("monthly","weekly","annual") and not (firm or hard_due or latest is not None):
                continue
            if not firm and not (activity and (latest is not None or anchor.day > base)):
                if not terms or duration<=0:
                    continue
                witness_required=True
            if anchor.kind not in ("weekly","monthly","annual"):
                if duration==0 and not (firm and latest is not None and activity):
                    continue
                if duration==1 and not (firm and activity and latest is not None or hard_due
                                        or re.search(r"必须|务必|承诺|答应|预约|约好了?|面试|booked|appointment|promised",clause,re.I)):
                    continue
        # Reuse the historical calendar priority as an ordering feature, never as a
        # confidence probability. Contextual support is added after visibility checks.
        priority=(3.5*explicit+1.8*firm+1.5*activity+.9*(latest is not None)+1.9*(duration>=2)
                  +.55*(duration>=7)+.8*hard_due+1.8*(action=="move"))
        confidence = min(.99, .73 + .14*explicit + .09*firm + .06*activity + .04*(latest is not None)
                         + .04*(action=="move") + .02*(anchor.day>base))
        result.append(Statement(action,anchor,latest,terms,round(confidence,2),explicit,generic,None,False,
                                witness_required,priority))
    return tuple(result)

# The bounded cache holds digests, classifications, integer token hashes and dates only.
# A cache hit never reuses a grant or accesses another turn. Visibility is rechecked per call.
_cache: OrderedDict[tuple,tuple[Statement,...]] = OrderedDict()
_lock = RLock()


def statements(domain: str, text: str, base: date) -> tuple[Statement,...]:
    cache_key = (domain,base,blake2b(text.encode("utf8"),digest_size=20).digest())
    with _lock:
        observed = _cache.get(cache_key)
    if observed is not None:
        return observed
    parsed = _process(text,base)
    with _lock:
        _cache[cache_key] = parsed
        if len(_cache)>32768:
            _cache.popitem(last=False)
    return parsed


def clear_cache() -> None:
    with _lock:
        _cache.clear()
