"""Time-based reminder candidates for a single authorized Steno snapshot.

Callers must scope the records by domain, permissions, revocation and the query
cutoff before indexing. Build a fresh index when that visible snapshot changes.
This module proposes original records for retrieval, not notifications.
"""

from __future__ import annotations

import calendar
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta, timezone
from functools import lru_cache
from typing import Any


def _parse_iso_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    s_clean = s.replace(" ", "T")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s_clean):
        s_clean += "T00:00:00Z"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", s_clean):
        s_clean += ":00Z"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", s_clean):
        s_clean += "Z"
    try:
        dt = datetime.fromisoformat(s_clean.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, OverflowError):
        return None


_EN_STOP = frozenset({
    "the", "a", "an", "to", "of", "in", "on", "at", "for", "with", "and", "or", "but", "is", "are", "was",
    "were", "be", "been", "being", "am", "it", "its", "this", "that", "these", "those", "my", "our", "your",
    "his", "her", "their", "i", "me", "we", "us", "you", "he", "him", "she", "they", "them", "just", "now",
    "so", "if", "when", "then", "from", "into", "onto", "about", "over", "out", "up", "down", "off", "back",
    "here", "there", "have", "has", "had", "do", "does", "did", "will", "would", "could", "should", "can",
    "need", "needs", "want", "wants", "get", "got", "going", "put", "putting", "make", "made", "take", "took",
    "very", "really", "actually", "still", "already", "also", "too", "only", "some", "any", "all", "one",
    "two", "more", "most", "much", "many", "not", "no", "don", "doesn", "didn", "won", "can", "cant", "dont",
    "im", "ive", "ill", "id", "thats", "its", "lets", "oh", "hey", "wait", "well", "okay", "ok", "yes",
    "yeah", "right", "before", "after", "while", "during", "until", "since", "because", "as", "by", "than",
    "what", "which", "who", "how", "where", "why", "today", "tomorrow", "yesterday", "earlier", "later",
    "time", "day", "days", "hour", "hours", "minute", "minutes", "week", "month", "year", "thing", "things",
    "way", "good", "great", "little", "new", "old", "first", "last", "next", "same", "other", "another",
})

_ZH_STOP = frozenset({
    "今天", "明天", "后天", "昨天", "刚才", "现在", "时候", "一下", "一个", "这个", "那个", "什么",
    "怎么", "可以", "应该", "需要", "已经", "还是", "或者", "因为", "所以", "但是", "不过", "如果",
    "要是", "以后", "之后", "之前", "记得", "提醒", "安排", "计划", "打算", "准备", "觉得", "知道",
    "告诉", "帮忙", "帮我", "我们", "你们", "他们", "自己", "这里", "那里", "事情", "问题",
    "上午", "下午", "晚上", "今晚", "明早", "明晚", "中午", "早上", "下周", "这周", "本周", "周末",
    "周一", "周二", "周三", "周四", "周五", "周六", "周日", "周天", "星期", "礼拜", "月底", "月末",
    "月初", "下月", "本月", "时间", "日子", "日程", "取消", "改期", "不用", "去了", "不去", "完成",
    "搞定", "办完", "提前", "推迟", "延后", "改到", "换到", "预约", "约定", "记得", "别忘",
})

_TOKEN_RE = re.compile(
    r"@[a-zA-Z0-9_]+|[a-zA-Z0-9_]+/[a-zA-Z0-9_./-]+|[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+|"
    r"[a-zA-Z][a-zA-Z0-9_-]{1,}|[\u4e00-\u9fff]{2,}"
)
_CODE_IDENT_RE = re.compile(
    r"`([^`]{2,64})`|(@[a-zA-Z0-9_]{2,})|([a-zA-Z0-9_-]+/[a-zA-Z0-9_./-]{2,})|"
    r"(\b[a-zA-Z]+_[a-zA-Z0-9_]+\b)|(\b[a-z]+[A-Z][a-zA-Z0-9]+\b)"
)


def _extract_content_tokens(text: str) -> tuple[str, ...]:
    """Extract normalized bilingual content tokens (EN words, code identifiers, ZH 2-grams/words)."""
    if not text:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    # 1. Exact code/path identifiers (high salience)
    for m in _CODE_IDENT_RE.finditer(text):
        tok = next((g for g in m.groups() if g), "").strip().lower()
        if tok and len(tok) >= 2 and tok not in seen:
            seen.add(tok)
            out.append(tok)
    # 2. General EN words & ZH segments (split long CJK runs into overlapping 2-grams)
    for m in _TOKEN_RE.finditer(text):
        raw = m.group(0)
        if "\u4e00" <= raw[0] <= "\u9fff":
            if len(raw) <= 4:
                if raw not in _ZH_STOP and raw not in seen:
                    seen.add(raw)
                    out.append(raw)
            if len(raw) >= 2:
                for i in range(len(raw) - 1):
                    bg = raw[i : i + 2]
                    if bg not in _ZH_STOP and bg not in seen:
                        seen.add(bg)
                        out.append(bg)
        else:
            low = raw.lower().strip("-_")
            if len(low) >= 3 and low not in _EN_STOP and low not in seen:
                seen.add(low)
                out.append(low)
    return tuple(out)


# ---------------------------------------------------------------------------
# Chinese & English Date / Time Resolution (No 14-day limit, Date + Intraday)
# ---------------------------------------------------------------------------

_CNY_DATES: dict[int, date] = {
    2020: date(2020, 1, 25), 2021: date(2021, 2, 12), 2022: date(2022, 2, 1), 2023: date(2023, 1, 22),
    2024: date(2024, 2, 10), 2025: date(2025, 1, 29), 2026: date(2026, 2, 17), 2027: date(2027, 2, 6),
    2028: date(2028, 1, 26), 2029: date(2029, 2, 13), 2030: date(2030, 2, 3), 2031: date(2031, 1, 23),
    2032: date(2032, 2, 11), 2033: date(2033, 1, 31), 2034: date(2034, 2, 19), 2035: date(2035, 2, 8),
}
_DUANWU_DATES: dict[int, date] = {
    2024: date(2024, 6, 10), 2025: date(2025, 5, 31), 2026: date(2026, 6, 19),
    2027: date(2027, 6, 9), 2028: date(2028, 5, 28), 2029: date(2029, 6, 16), 2030: date(2030, 6, 5),
}
_MIDAUTUMN_DATES: dict[int, date] = {
    2024: date(2024, 9, 17), 2025: date(2025, 10, 6), 2026: date(2026, 9, 25),
    2027: date(2027, 9, 15), 2028: date(2028, 10, 3), 2029: date(2029, 9, 22), 2030: date(2030, 9, 12),
}
_QINGMING_DATES: dict[int, date] = {
    2024: date(2024, 4, 4), 2025: date(2025, 4, 4), 2026: date(2026, 4, 5),
    2027: date(2027, 4, 5), 2028: date(2028, 4, 4), 2029: date(2029, 4, 4), 2030: date(2030, 4, 5),
}

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_EN_NUM = {
    "a": 1.0, "an": 1.0, "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0,
    "six": 6.0, "seven": 7.0, "eight": 8.0, "nine": 9.0, "ten": 10.0, "eleven": 11.0, "twelve": 12.0,
    "fifteen": 15.0, "twenty": 20.0, "thirty": 30.0, "forty-five": 45.0, "half": 0.5,
}
_ZH_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_EN_WEEKDAY = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
_EN_MONTH = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_SENT_SPLIT_RE = re.compile(r"[。！？!?；;\n]+|(?<=[.!?])\s+")
_ABS_DATE_RE = re.compile(r"(?P<y>\d{4})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})[日号]?")
_CN_MD_RE = re.compile(
    r"(?P<m>十二|十一|十|[一二三四五六七八九]|\d{1,2})月"
    r"(?P<d>三十一|三十|二十[一二三四五六七八九]|二十|十[一二三四五六七八九]|十|[一二三四五六七八九]|\d{1,2})[日号]"
)
_EN_MD_RE = re.compile(
    r"\b(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+"
    r"(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(?P<y>\d{4}))?\b",
    re.I,
)
_EN_DM_RE = re.compile(
    r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?"
    r"(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:,?\s*(?P<y>\d{4}))?\b",
    re.I,
)
_ZH_WEEKDAY_RE = re.compile(r"(?P<prefix>下下|下个?|这个?|本)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天])")
_EN_WEEKDAY_RE = re.compile(
    r"\b(?P<prefix>next|this|coming)?\s*(?P<wd>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b",
    re.I,
)
_ZH_REL_DAYS_RE = re.compile(r"(?:过|再过)?(?P<n>三十|二十[一二三四五六七八九]?|十[一二三四五六七八九]?|[一二两三四五六七八九]|\d{1,3})天(?:后|之后|以后|左右)")
_ZH_REL_WEEKS_RE = re.compile(r"(?:过|再过)?(?P<n>[一二两三四五六七八九十]|\d{1,2})(?:个)?(?:周|星期|礼拜)(?:后|之后|以后)")
_EN_REL_DAYS_RE = re.compile(r"\b(?:in|after)\s+(?P<n>\d{1,3}|one|two|three|four|five|six|seven|ten)\s+days?\b", re.I)
_EN_REL_WEEKS_RE = re.compile(r"\b(?:in|after)\s+(?P<n>\d{1,2}|a|an|one|two|three|four)\s+weeks?\b", re.I)
_ZH_MONTH_DAY_RE = re.compile(
    r"(?P<which>下个月|下月|本月|这个月)(?P<d>三十一|三十|二十[一二三四五六七八九]|二十|十[一二三四五六七八九]|十|[一二三四五六七八九]|\d{1,2})[日号]"
)
_ZH_FESTIVAL_RE = re.compile(
    r"(?P<fest>春节|除夕|元旦|国庆|清明|端午|中秋|五一|劳动节|圣诞|元宵)(?:(?P<dir>前|后)(?P<num>[一二两三四五六七八九十]|\d{1,2})天)?"
)

# Intraday duration & clock regexes
_EN_DUR_COMPOUND_RE = re.compile(
    r"\b(?:in|after|for|within|takes?|needs?|lasts?|stays?\s+\w+\s+for|unlocks?\s+(?:in|after)|"
    r"opens?\s+(?:in|after)|ready\s+(?:in|after)|usable\s+(?:in|after)?|slots?)\s+"
    r"(?:about\s+|around\s+|roughly\s+|exactly\s+)?"
    r"(?P<h>\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:hours?|hrs?)"
    r"\s*(?:and\s+)?(?P<m>\d+|thirty|fifteen|forty-five)\s*(?:minutes?|mins?)\b",
    re.I,
)
_EN_DUR_SIMPLE_RE = re.compile(
    r"\b(?:in|after|for|within|takes?|needs?|lasts?|stays?\s+\w+\s+for|unlocks?\s+(?:in|after)|"
    r"opens?\s+(?:in|after)|ready\s+(?:in|after)|usable\s+(?:in|after)?|assigns?\s+[\w\s]{0,20})\s+"
    r"(?:about\s+|around\s+|roughly\s+|exactly\s+)?"
    r"(?P<val>half\s+an?|\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"fifteen|twenty|thirty|forty-five)\s*"
    r"(?P<unit>hours?|hrs?|minutes?|mins?)\b",
    re.I,
)
_EN_DUR_POST_RE = re.compile(
    r"\b(?:exactly\s+)?(?P<val>half\s+an?|\d+(?:\.\d+)?|an?|one|two|three|four|five|six|"
    r"seven|eight|nine|ten|fifteen|twenty|thirty|forty-five)\s*"
    r"(?P<unit>hours?|hrs?|minutes?|mins?)\s+(?:later|from\s+now|after\s+(?:check-in|"
    r"activation|start|starting|submission|now|this))\b",
    re.I,
)
_ZH_DUR_RE = re.compile(
    r"(?:过|再过)?(?P<half>半个?小时|一刻钟)(?:后|之后|以后)?|"
    r"(?:过|再过)?(?P<h>\d+(?:\.\d+)?|[一二两三四五六七八九十])个?(?P<h_half>半)?小时(?:后|之后|以后)|"
    r"(?:过|再过)?(?P<m>\d+|[一二两三四五六七八九十]+)分钟(?:后|之后|以后)"
)

_EN_CLOCK_AMPM_RE = re.compile(
    r"\b(?:at|by|until|around|before|"
    r"right\s+at)\s+(?:exactly\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)\b",
    re.I,
)
_EN_CLOCK_BARE_AMPM_RE = re.compile(r"\b(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?P<ap>a\.?m\.?|p\.?m\.?)\b", re.I)
_EN_CLOCK_24H_RE = re.compile(
    r"\b(?:at|by|until|around|before|right\s+at)\s+(?:exactly\s+)?(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)\b",
    re.I,
)
_EN_MIDNIGHT_NOON_RE = re.compile(r"\b(?:at|by|until|around|before|right\s+at)\s+(?P<kw>midnight|noon)\b", re.I)
_ZH_CLOCK_RE = re.compile(
    r"(?P<period>早上|早晨|上午|中午|下午|傍晚|晚上|今晚|明早|明晚)?"
    r"(?P<h>\d{1,2}|十[一二]|[一二两三四五六七八九十])[点时](?P<m>半|一刻|三刻|\d{1,2}分?)?"
)

# Cues for commitment, cancel, reschedule, past-only recap, pure question
_CANCEL_CUE_RE = re.compile(
    r"(?:取消|作废|不用去|不去了|别提醒|不用提醒|不用再提醒|撤销|推掉了|算了不|已经完成|已完成|"
    r"办完了|搞定了|已经买好了|已经交了|已经还了|已经弄好了|不用去了|改主意不|"
    r"\bcancel(?:led|ed)?\b|\bcall(?:ed)?\s+off\b|\bno\s+longer\s+need\b|\bdon't\s+remind\b|"
    r"\bcompleted\b|\balready\s+(?:done|paid|bought|finished|submitted|handled|taken\s+care\s+of)\b)",
    re.I,
)
_RESCHEDULE_CUE_RE = re.compile(
    r"(?:改期|改为|改成|改到|推迟到|延后到|提前到|换成|换到|调整到|挪到|"
    r"\breschedul(?:ed|e)\b|\bmoved\s+to\b|\bpostponed\s+to\b|\bpushed\s+back\s+to\b|\bchanged\s+to\b)",
    re.I,
)
_STRICT_SCHED_RE = re.compile(
    r"(?:提醒我|记得提醒|别忘了|预约|约了|约好|定在|定于|安排在|改期|改到|推迟到|延后到|提前到|"
    r"截止|到期|期限|最后一天|截稿|交稿|交付|提交|汇报|验收|答辩|评审|上线|发布|签约|开标|"
    r"复查|复诊|体检|挂号|看牙|洗牙|打疫苗|做手术|产检|门诊|"
    r"面试|笔试|考试|考证|驾考|报名|抢票|"
    r"航班|起飞|高铁|火车|出差|接机|送机|登机|签证|办签|"
    r"交房租|房租|信用卡|还款|缴费|续费|交费|年审|年检|保养|报税|报销|开票|打款|结算|尾款|"
    r"婚礼|纪念日|周年|过户|提车|交车|收房|验房|退房|退租|搬家|入职|离职|公证|开庭|"
    r"演唱会|音乐会|演出|比赛|展览|讲座|培训|发布会|展会|开会|"
    r"\b(?:remind|remember|don't\s+forget|appointment|meeting|deadline|due|flight|train|schedule|scheduled|"
    r"exam|interview|birthday|anniversary|renew|submit|deliver|launch|checkup|dentist|doctor|"
    r"unlocks?|opens?|appears?|releases?|protocol|countdown|pact|toast|salute|reveal|unmute|unmuting)\b)",
    re.I,
)
_PROSPECTIVE_COMMITMENT_RE = re.compile(
    r"(?:提醒|记得|别忘|预约|约了|约好|定在|定于|安排|计划|打算|准备|需要|必须|得|要|"
    r"截止|到期|期限|最后一天|截稿|交稿|交付|提交|汇报|验收|答辩|评审|上线|发布|签约|"
    r"开会|复查|复诊|体检|挂号|看牙|洗牙|打疫苗|面试|笔试|考试|报名|抢票|值班|培训|讲座|"
    r"航班|起飞|高铁|火车|出发|出差|接机|送机|签证|房租|还款|缴费|续费|年审|年检|保养|维修|报税|报销|开票|打款|结算|"
    r"婚礼|生日|纪念日|聚餐|聚会|搬家|入职|离职|过户|提车|交车|收房|退房|取件|寄|还书|续签|公证|开庭|演出|比赛|展览|"
    r"\b(?:remind|remember|don't\s+forget|appointment|meeting|deadline|due|flight|train|schedule|scheduled|"
    r"plan|need\s+to|have\s+to|has\s+to|must|going\s+to|supposed\s+to|booked|reserved|exam|interview|"
    r"birthday|anniversary|renew|pay|submit|deliver|launch|trip|checkup|dentist|doctor|call|toast|"
    r"unlocks?|opens?|appears?|releases?|starts?|begins?|cue|countdown|pact|protocol|salute|reveal|"
    r"unmute|unmuting|wave|confirm|lift|move|peel|step\s+outside|stepping\s+onto|walk\s+out|head(?:ing)?\s+to)\b)",
    re.I,
)
_SPECIFIC_CAL_DATE_RE = re.compile(
    r"(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?|"
    r"(?:十二|十一|十|[一二三四五六七八九]|\d{1,2})月(?:三十一|三十|二十[一二三四五六七八九]|二十|十[一二三四五六七八九]|十|[一二三四五六七八九]|\d{1,2})[日号]|"
    r"(?:下个月|下月|本月|这个月)(?:三十一|三十|二十[一二三四五六七八九]|二十|十[一二三四五六七八九]|十|[一二三四五六七八九]|\d{1,2})[日号]|"
    r"(?:下下|下个?|这个?|本)(?:周|星期|礼拜)[一二三四五六日天]|"
    r"(?:过|再过)?(?:三十|二十[一二三四五六七八九]?|十[一二三四五六七八九]?|[一二两三四五六七八九]|\d{1,3})天(?:后|之后|以后)|"
    r"(?:过|再过)?(?:[一二两三四五六七八九十]|\d{1,2})(?:个)?(?:周|星期|礼拜)(?:后|之后|以后)|"
    r"(?:月底|月末|下月底|下月末|下月初)|"
    r"(?:春节|除夕|元旦|国庆|清明|端午|中秋|五一|劳动节|圣诞|元宵)(?:(?:前|后)(?:[一二两三四五六七八九十]|\d{1,2})天)?|"
    r"(?:大后天|后天)|"
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}\b|"
    r"\b(?:in|after)\s+(?:\d{1,3}|one|two|three|four|five|six|seven|ten)\s+(?:days?|weeks?)\b|"
    r"\b(?:this|next|coming)\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b)",
    re.I,
)
_TENTATIVE_HEDGE_RE = re.compile(
    r"(?:说不定|看情况|到时候再说|不确定|不一定|还没定|再看看|或许|也许|可能只是|"
    r"\b(?:maybe|might|not\s+sure|we'll\s+see|uncertain|tentative)\b)",
    re.I,
)
_PAST_DURATION_RE = re.compile(
    r"\b(?:slept|drove|walked|waited|worked|studied|ran|flew|sat|spent|took\s+me|lasted|"
    r"was\s+stuck|delayed)\s+(?:for\s+)?\d+",
    re.I,
)
_PURE_DATE_PAST_RECAP_RE = re.compile(
    r"(?:(?:已经|早就|刚刚|刚才)(?:开|办|买|写|做|吃|改|跑|交|发|打|去|看|签|考|面)完了|"
    r"(?:已经|早就)去过了|结束了|已经过去了|上回|去年|前年|以前|小时候|当年)",
    re.I,
)
_EMOTIONAL_DISTRESS_RE = re.compile(
    r"(?:难受|委屈|想哭|崩溃|自责|烦死了|先别劝我|不想说话|吵架)",
    re.I,
)
_HYPOTHETICAL_ZH_RE = re.compile(
    r"(?:要是.{1,35}(?:就好了|该多好|多好|的话)|如果.{1,35}(?:就好了|该多好|多好)|"
    r"假如|万一|要能.{1,25}就好了|真希望|做梦都想|哪天(?:能|要是|如果)|要是能)"
)
_HYPOTHETICAL_EN_RE = re.compile(
    r"\b(?:if\s+only|i\s+wish|wish\s+i\s+(?:had|got|could|were)|would\s+be\s+(?:nice|great|awesome)\s+if|"
    r"imagine\s+if|what\s+if|suppose\s+i|hypothetically|dream\s+of\s+getting|hope\s+i\s+(?:can|will|someday))\b",
    re.I,
)


def _is_hypothetical_text(text: str) -> bool:
    return bool(_HYPOTHETICAL_ZH_RE.search(text or "") or _HYPOTHETICAL_EN_RE.search(text or ""))


def _parse_cn_int(s: str) -> int | None:
    if not s:
        return None
    if s.isdecimal():
        digits = s.lstrip("0") or "0"
        return int(digits) if len(digits) <= 4 else None
    if s in _CN_NUM:
        return _CN_NUM[s]
    if s == "十":
        return 10
    if s.startswith("十") and len(s) == 2 and s[1] in _CN_NUM:
        return 10 + _CN_NUM[s[1]]
    if s.endswith("十") and len(s) == 2 and s[0] in _CN_NUM:
        return _CN_NUM[s[0]] * 10
    if len(s) == 3 and s[1] == "十" and s[0] in _CN_NUM and s[2] in _CN_NUM:
        return _CN_NUM[s[0]] * 10 + _CN_NUM[s[2]]
    return None


def _parse_en_float(s: str) -> float | None:
    low = (s or "").strip().lower()
    if low.startswith("half"):
        return 0.5
    if low in _EN_NUM:
        return _EN_NUM[low]
    try:
        return float(low)
    except (ValueError, OverflowError):
        return None


def _next_month_date(base_d: date, day_num: int, next_month: bool) -> date | None:
    yr, mo = base_d.year, base_d.month
    if next_month:
        mo += 1
        if mo > 12:
            mo = 1
            yr += 1
    max_d = calendar.monthrange(yr, mo)[1]
    if 1 <= day_num <= max_d:
        return date(yr, mo, day_num)
    return None


def _resolve_dates_extended(text: str, base_dt: datetime | None) -> list[date]:
    """Resolve explicit, relative, calendar and festival dates in Chinese and English."""
    if not text:
        return []
    out: list[date] = []
    # 1. Explicit YYYY-MM-DD / YYYY年M月D日
    for m in _ABS_DATE_RE.finditer(text):
        try:
            out.append(date(int(m.group("y")), int(m.group("m")), int(m.group("d"))))
        except ValueError:
            pass
    if base_dt is None:
        return list(dict.fromkeys(out))

    base_d = base_dt.date()

    # 2. Chinese M月D日/号
    for m in _CN_MD_RE.finditer(text):
        mm = _parse_cn_int(m.group("m"))
        dd = _parse_cn_int(m.group("d"))
        if mm and dd:
            try:
                cand = date(base_d.year, mm, dd)
                if (base_d - cand).days > 180:
                    cand = date(base_d.year + 1, mm, dd)
                out.append(cand)
            except ValueError:
                pass

    # 3. English Month Day / Day of Month
    for pat in (_EN_MD_RE, _EN_DM_RE):
        for m in pat.finditer(text):
            mm = _EN_MONTH.get(m.group("mon").lower())
            dd = int(m.group("d"))
            yy_s = m.group("y")
            if mm and 1 <= dd <= 31:
                try:
                    yr = int(yy_s) if yy_s else base_d.year
                    cand = date(yr, mm, dd)
                    if not yy_s and (base_d - cand).days > 180:
                        cand = date(yr + 1, mm, dd)
                    out.append(cand)
                except ValueError:
                    pass

    # 4. Chinese festivals ± N days
    for m in _ZH_FESTIVAL_RE.finditer(text):
        fest = m.group("fest")
        num_s = m.group("num")
        offset = 0
        if num_s:
            n_val = _parse_cn_int(num_s)
            if n_val is not None:
                offset = -n_val if m.group("dir") == "前" else n_val
        anchor: date | None = None
        if fest in ("春节", "除夕", "元宵"):
            for yr in (base_d.year, base_d.year + 1):
                cny = _CNY_DATES.get(yr)
                if cny:
                    a = cny + timedelta(days={"除夕": -1, "元宵": 14}.get(fest, 0))
                    if (a - base_d).days >= -15:
                        anchor = a
                        break
        elif fest == "端午":
            for yr in (base_d.year, base_d.year + 1):
                a = _DUANWU_DATES.get(yr)
                if a and (a - base_d).days >= -15:
                    anchor = a
                    break
        elif fest == "中秋":
            for yr in (base_d.year, base_d.year + 1):
                a = _MIDAUTUMN_DATES.get(yr)
                if a and (a - base_d).days >= -15:
                    anchor = a
                    break
        elif fest == "清明":
            for yr in (base_d.year, base_d.year + 1):
                a = _QINGMING_DATES.get(yr)
                if a and (a - base_d).days >= -15:
                    anchor = a
                    break
        else:
            fixed_map = {"元旦": (1, 1), "五一": (5, 1), "劳动节": (5, 1), "国庆": (10, 1), "圣诞": (12, 25)}
            if fest in fixed_map:
                mm, dd = fixed_map[fest]
                a = date(base_d.year, mm, dd)
                if (a - base_d).days < -15:
                    a = date(base_d.year + 1, mm, dd)
                anchor = a
        if anchor is not None:
            out.append(anchor + timedelta(days=offset))

    # 5. Relative days / weeks (ZH + EN)
    if "大后天" in text:
        out.append(base_d + timedelta(days=3))
    if "后天" in text and "大后天" not in text:
        out.append(base_d + timedelta(days=2))
    if "明天" in text or "明日" in text or re.search(r"\btomorrow\b", text, re.I):
        out.append(base_d + timedelta(days=1))
    if "今天" in text or "今日" in text or "今晚" in text or re.search(r"\b(?:today|tonight)\b", text, re.I):
        out.append(base_d)
    if re.search(r"\bday\s+after\s+tomorrow\b", text, re.I):
        out.append(base_d + timedelta(days=2))

    for m in _ZH_REL_DAYS_RE.finditer(text):
        n = _parse_cn_int(m.group("n"))
        if n is not None and 1 <= n <= 365:
            out.append(base_d + timedelta(days=n))
    for m in _ZH_REL_WEEKS_RE.finditer(text):
        n = _parse_cn_int(m.group("n"))
        if n is not None and 1 <= n <= 52:
            out.append(base_d + timedelta(days=7 * n))
    for m in _EN_REL_DAYS_RE.finditer(text):
        v = _parse_en_float(m.group("n"))
        if v is not None and 1 <= int(v) <= 365:
            out.append(base_d + timedelta(days=int(v)))
    for m in _EN_REL_WEEKS_RE.finditer(text):
        v = _parse_en_float(m.group("n"))
        if v is not None and 1 <= int(v) <= 52:
            out.append(base_d + timedelta(days=7 * int(v)))

    # 6. Month-day & month-end/start (ZH) — intentionally skip bare "N号" to avoid "1号线/2号楼" false hits
    for m in _ZH_MONTH_DAY_RE.finditer(text):
        which = m.group("which")
        dd = _parse_cn_int(m.group("d"))
        if dd:
            cand = _next_month_date(base_d, dd, next_month=("下" in which))
            if cand is not None:
                out.append(cand)
    if "下月底" in text or "下月末" in text:
        yr, mo = (base_d.year + 1, 1) if base_d.month == 12 else (base_d.year, base_d.month + 1)
        out.append(date(yr, mo, calendar.monthrange(yr, mo)[1]))
    elif "月底" in text or "月末" in text:
        out.append(date(base_d.year, base_d.month, calendar.monthrange(base_d.year, base_d.month)[1]))
    if "下月初" in text:
        yr, mo = (base_d.year + 1, 1) if base_d.month == 12 else (base_d.year, base_d.month + 1)
        out.append(date(yr, mo, 1))

    # 7. Weekdays (ZH + EN)
    for m in _ZH_WEEKDAY_RE.finditer(text):
        pref = (m.group("prefix") or "").rstrip("个")
        target_wd = _ZH_WEEKDAY[m.group("wd")]
        cur_wd = base_d.weekday()
        monday = base_d - timedelta(days=cur_wd)
        if pref == "下下":
            out.append(monday + timedelta(days=14 + target_wd))
        elif pref == "下":
            out.append(monday + timedelta(days=7 + target_wd))
        elif pref in ("这", "本"):
            out.append(monday + timedelta(days=target_wd))
        else:
            diff = (target_wd - cur_wd) % 7
            out.append(base_d + timedelta(days=diff))
    for m in _EN_WEEKDAY_RE.finditer(text):
        pref = (m.group("prefix") or "").lower()
        target_wd = _EN_WEEKDAY[m.group("wd").lower()]
        cur_wd = base_d.weekday()
        monday = base_d - timedelta(days=cur_wd)
        if pref == "next":
            cand = monday + timedelta(days=7 + target_wd)
            out.append(cand)
        elif pref == "this":
            cand = monday + timedelta(days=target_wd)
            if cand < base_d:
                cand = cand + timedelta(days=7)
            out.append(cand)
        else:
            diff = (target_wd - cur_wd) % 7
            if diff == 0:
                diff = 7
            out.append(base_d + timedelta(days=diff))

    if re.search(r"(?<!上)(?<!上个)下个?周末", text):
        cur_wd = base_d.weekday()
        sat = base_d - timedelta(days=cur_wd) + timedelta(days=12)
        out.append(sat)
        out.append(sat + timedelta(days=1))
    elif re.search(r"(?<!上)(?<!上个)周末", text):
        cur_wd = base_d.weekday()
        if cur_wd < 5:
            sat = base_d + timedelta(days=(5 - cur_wd))
            out.append(sat)
            out.append(sat + timedelta(days=1))

    return list(dict.fromkeys(out))


def _resolve_intraday_due(text: str, rec_dt: datetime) -> datetime | None:
    """Resolve intraday hour/minute due timestamp anchored strictly to rec_dt."""
    if not text or rec_dt is None:
        return None
    if _PAST_DURATION_RE.search(text):
        return None

    # 1. English compound relative duration ("2 hours and 30 minutes")
    m = _EN_DUR_COMPOUND_RE.search(text)
    if m:
        h = _parse_en_float(m.group("h"))
        mins = _parse_en_float(m.group("m"))
        if h is not None and mins is not None:
            total_m = h * 60.0 + mins
            if 5.0 <= total_m <= 24.0 * 60.0:
                return rec_dt + timedelta(minutes=total_m)

    # 2. English simple or post-positioned duration, e.g. "4 hours after check-in".
    for pat in (_EN_DUR_SIMPLE_RE, _EN_DUR_POST_RE):
        m = pat.search(text)
        if m:
            val = _parse_en_float(m.group("val"))
            unit = m.group("unit").lower()
            if val is not None:
                total_m = val * 60.0 if unit.startswith(("h", "hr")) else val
                if 5.0 <= total_m <= 24.0 * 60.0:
                    return rec_dt + timedelta(minutes=total_m)

    # 3. Chinese relative duration ("半小时后", "30分钟后", "2小时后")
    m = _ZH_DUR_RE.search(text)
    if m:
        if m.group("half"):
            total_m = 15.0 if "刻" in m.group("half") else 30.0
            return rec_dt + timedelta(minutes=total_m)
        if m.group("h"):
            hv = _parse_en_float(m.group("h")) if m.group("h")[0].isdigit() else _parse_cn_int(m.group("h"))
            if hv is not None:
                total_m = float(hv) * 60.0 + (30.0 if m.group("h_half") else 0.0)
                if 5.0 <= total_m <= 24.0 * 60.0:
                    return rec_dt + timedelta(minutes=total_m)
        if m.group("m"):
            mv = _parse_cn_int(m.group("m"))
            if mv is not None and 5 <= mv <= 24 * 60:
                return rec_dt + timedelta(minutes=mv)

    # 4. Midnight / Noon
    m = _EN_MIDNIGHT_NOON_RE.search(text)
    if m:
        kw = m.group("kw").lower()
        if kw == "midnight":
            next_day = rec_dt.date() + timedelta(days=1)
            return datetime.combine(next_day, dt_time(0, 0), tzinfo=rec_dt.tzinfo)
        else:
            cand = datetime.combine(rec_dt.date(), dt_time(12, 0), tzinfo=rec_dt.tzinfo)
            if cand <= rec_dt + timedelta(minutes=4):
                cand = cand + timedelta(days=1)
            return cand

    # 5. English AM/PM or 24h explicit clock time
    for pat in (_EN_CLOCK_AMPM_RE, _EN_CLOCK_BARE_AMPM_RE):
        m = pat.search(text)
        if m:
            hh = int(m.group("h"))
            mm = int(m.group("m") or 0)
            ap = m.group("ap").lower().replace(".", "")
            if 1 <= hh <= 12 and 0 <= mm <= 59:
                if ap == "pm" and hh != 12:
                    hh += 12
                elif ap == "am" and hh == 12:
                    hh = 0
                cand = datetime.combine(rec_dt.date(), dt_time(hh, mm), tzinfo=rec_dt.tzinfo)
                if cand <= rec_dt + timedelta(minutes=4):
                    if re.search(r"\b(?:tomorrow|next\s+day)\b", text, re.I):
                        cand = cand + timedelta(days=1)
                    else:
                        return None
                return cand

    m = _EN_CLOCK_24H_RE.search(text)
    if m:
        hh = int(m.group("h"))
        mm = int(m.group("m"))
        cand = datetime.combine(rec_dt.date(), dt_time(hh, mm), tzinfo=rec_dt.tzinfo)
        if cand <= rec_dt + timedelta(minutes=4):
            if re.search(r"\b(?:tomorrow|next\s+day)\b", text, re.I):
                cand = cand + timedelta(days=1)
            else:
                return None
        return cand

    # 6. Chinese explicit clock time ("下午三点", "今晚8点半")
    m = _ZH_CLOCK_RE.search(text)
    if m and _PROSPECTIVE_COMMITMENT_RE.search(text):
        period = m.group("period") or ""
        hh_raw = m.group("h")
        hh = int(hh_raw) if hh_raw.isdigit() else _parse_cn_int(hh_raw)
        if hh is not None and 0 <= hh <= 23:
            mm_raw = m.group("m") or ""
            if mm_raw == "半":
                mm = 30
            elif mm_raw == "一刻":
                mm = 15
            elif mm_raw == "三刻":
                mm = 45
            elif mm_raw:
                mm_digits = re.sub(r"\D", "", mm_raw)
                mm = int(mm_digits) if mm_digits else 0
            else:
                mm = 0
            if period in ("下午", "傍晚", "晚上", "今晚", "明晚") and 1 <= hh <= 11:
                hh += 12
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                day_off = 1 if period in ("明早", "明晚") or "明天" in text else 0
                cand = datetime.combine(rec_dt.date() + timedelta(days=day_off), dt_time(hh, mm), tzinfo=rec_dt.tzinfo)
                if cand > rec_dt + timedelta(minutes=4):
                    return cand

    return None


@dataclass
class DueEntry:
    """At most one selected reminder per source record."""

    due_ts_epoch: float
    granularity: str  # "minute" | "day"
    record_id: str
    version: int
    action_summary: str
    status: str  # "active" | "cancelled" | "completed" | "superseded"
    rec_ts_epoch: float
    due_date_iso: str
    due_iso: str
    topic_tokens: tuple[str, ...] = ()
    confidence: float = 0.8


@dataclass(frozen=True, slots=True)
class _Invalidation:
    status: str
    epoch: float
    tokens: frozenset[str]
    dates: frozenset[str]


@dataclass(frozen=True)
class _Candidate:
    """Immutable syntax only. ID, version and status are assigned on authorized replay."""

    due_ts_epoch: float
    granularity: str
    action_summary: str
    rec_ts_epoch: float
    due_date_iso: str
    due_iso: str
    topic_tokens: tuple[str, ...]
    confidence: float


class DueRowParser:
    """Store-local memo of single-row syntax; never stores visible IDs or applies changes."""

    def __init__(self) -> None:
        # ISO strings (not datetime equality) distinguish equal instants on different local days.
        self._memo = lru_cache(maxsize=16384)(self._parse)

    def prepare(
        self, rec: Mapping[str, Any],
    ) -> tuple[_Invalidation | None, _Candidate | None, tuple[str, ...]]:
        """Prepare a row without consulting other rows, the request clock, or permissions."""
        user = str(rec.get("user") or rec.get("user_text") or "").strip()
        primary = user or str(rec.get("text") or rec.get("raw_text") or "").strip()
        assistant = str(rec.get("assistant") or rec.get("assistant_text") or "").strip()
        raw_time = rec.get("timestamp") or rec.get("time")
        op = str(rec.get("five4_op") or "").strip().lower()
        targets = rec.get("supersedes_ids") or rec.get("supersedes") or ()
        explicit = (targets,) if isinstance(targets, str) else tuple(targets)
        if target := str(rec.get("five4_target") or "").strip():
            explicit += (target,)
        # Which records are affected is determined on replay, not stored in the memo.
        parse = self._memo if isinstance(raw_time, str) else self._parse
        change, candidate = parse(primary, assistant, raw_time, bool(rec.get("date_only")), op, bool(explicit))
        return change, candidate, explicit

    @staticmethod
    def _parse(
        primary_txt: str, asst_txt: str, raw_time: Any, date_only: bool, op: str, has_targets: bool,
    ) -> tuple[_Invalidation | None, _Candidate | None]:
        if not primary_txt and not asst_txt:
            return None, None
        rec_dt = _parse_iso_dt(raw_time)
        if rec_dt is None or not 1 < rec_dt.year < 9998:
            return None, None
        date_only = date_only or (isinstance(raw_time, str) and len(raw_time.strip()) == 10)
        is_cancel = op in ("cancel", "delete", "retract", "done", "complete") or bool(
            _CANCEL_CUE_RE.search(primary_txt)
        )
        is_resched = op in ("reschedule", "update", "replace") or bool(_RESCHEDULE_CUE_RE.search(primary_txt))
        change = None
        if is_cancel or is_resched or has_targets:
            # Full-text dates only affect invalidation. Commitment dates are sentence-local.
            change = _Invalidation(
                "cancelled" if is_cancel else "superseded",
                rec_dt.timestamp(),
                frozenset(_extract_content_tokens(primary_txt)),
                frozenset(d.isoformat() for d in _resolve_dates_extended(primary_txt, rec_dt)),
            )
            if is_cancel and not is_resched:
                return change, None

        # Extract at most 1 highest-confidence DueEntry across sentences
        best_entry: _Candidate | None = None
        sources: list[tuple[str, str]] = []
        if primary_txt:
            sources.append(("user", primary_txt))
        if asst_txt:
            sources.append(("assistant", asst_txt))

        for role, full_txt in sources:
            if best_entry is not None and best_entry.confidence >= 0.90:
                break
            sents = [s.strip() for s in _SENT_SPLIT_RE.split(full_txt) if s.strip()]
            for s in sents:
                # Assistant turns only count if explicitly confirming a commitment/reminder.
                if role == "assistant" and not re.search(r"(?:答应|提醒你|记下来|帮你记|备忘|noted|remind\s+you)", s, re.I):
                    continue
                strict_cue = bool(_STRICT_SCHED_RE.search(s))
                rescheduled = bool(_RESCHEDULE_CUE_RE.search(s))
                has_strict = strict_cue or rescheduled
                has_spec_date = bool(_SPECIFIC_CAL_DATE_RE.search(s))
                # A day-only source cannot enter the intraday branch; reject impossible dates early.
                if date_only and not (has_strict or has_spec_date):
                    continue
                if _CANCEL_CUE_RE.search(s) and not rescheduled:
                    continue
                if _PURE_DATE_PAST_RECAP_RE.search(s):
                    continue
                # Skip pure hypothetical wishes without reminder commitment
                if _is_hypothetical_text(s) and not re.search(r"(?:提醒|remind)", s, re.I):
                    continue
                # Skip bare factual questions with no commitment cue
                if (s.endswith("?") or s.endswith("？")) and not strict_cue:
                    continue

                # 1. Try intraday minute-level due time first
                intraday_dt = None if date_only else _resolve_intraday_due(s, rec_dt)
                if intraday_dt is not None:
                    delta_h = (intraday_dt - rec_dt).total_seconds() / 3600.0
                    # Intraday granularity if within 18 hours (covers same-day + overnight countdowns)
                    if 0.08 <= delta_h <= 18.0:
                        if _PROSPECTIVE_COMMITMENT_RE.search(s) or re.search(
                            r"\b(?:exactly|unlocks?|opens?|appears?|ready|protocol|countdown|timer|pact)\b", s, re.I
                        ):
                            toks = tuple(_extract_content_tokens(s)[:12])
                            cand_e = _Candidate(
                                due_ts_epoch=intraday_dt.timestamp(),
                                granularity="minute",
                                action_summary=s[:80],
                                rec_ts_epoch=rec_dt.timestamp(),
                                due_date_iso=intraday_dt.date().isoformat(),
                                due_iso=intraday_dt.strftime("%Y-%m-%dT%H:%M"),
                                topic_tokens=toks,
                                confidence=0.96,
                            )
                            if best_entry is None or cand_e.confidence > best_entry.confidence:
                                best_entry = cand_e
                            break

                # 2. Try date-level commitment (up to 400 days ahead)
                if _TENTATIVE_HEDGE_RE.search(s) and not strict_cue:
                    continue
                # Casual "明天/周末" without a specific date requires a strict scheduling cue.
                if not has_strict and (not has_spec_date or not _PROSPECTIVE_COMMITMENT_RE.search(s)):
                    continue
                cand_dates = _resolve_dates_extended(s, rec_dt)
                if cand_dates:
                    min_delta = 1 if has_strict else 2
                    future_dates = [
                        d for d in cand_dates
                        if rec_dt.date() + timedelta(days=min_delta) <= d <= rec_dt.date() + timedelta(days=400)
                    ]
                    if not future_dates:
                        continue
                    target_d = future_dates[-1] if rescheduled else future_dates[0]
                    day_dt = datetime.combine(target_d, dt_time(0, 0), tzinfo=rec_dt.tzinfo or timezone.utc)
                    toks = tuple(_extract_content_tokens(s)[:12])
                    conf = 0.92 if (has_strict and has_spec_date) else (0.85 if has_strict else 0.78)
                    if role == "assistant":
                        conf -= 0.10
                    cand_e = _Candidate(
                        due_ts_epoch=day_dt.timestamp(),
                        granularity="day",
                        action_summary=s[:80],
                        rec_ts_epoch=rec_dt.timestamp(),
                        due_date_iso=target_d.isoformat(),
                        due_iso=target_d.isoformat(),
                        topic_tokens=toks,
                        confidence=conf,
                    )
                    if best_entry is None or cand_e.confidence > best_entry.confidence:
                        best_entry = cand_e
        return change, best_entry


class DueTimeIndex:
    """Index day-level and intraday reminders in a single visible snapshot.

    Invariants:
    - At most 1 DueEntry per valid commitment record (references record_id & version).
    - Bisect into sorted due times, then inspect the matching range.
    - Retrieve at most three candidates by default.
    - Synchronous invalidation on cancel / complete / reschedule / supersede.
    """

    def __init__(self) -> None:
        self._entries_by_rid: dict[str, DueEntry] = {}
        # Sorted parallel arrays by granularity for O(log N) range queries
        self._min_ts: list[float] = []
        self._min_rids: list[str] = []
        self._day_ts: list[float] = []
        self._day_rids: list[str] = []
        self._invalidated_ids: frozenset[str] = frozenset()
        self._sorted_dirty: bool = False
        # Inverted map: topic_token / due_date_iso -> set[record_id] for topic-based invalidation
        self._topic_to_rids: dict[str, set[str]] = defaultdict(set)
        self._date_to_rids: dict[str, set[str]] = defaultdict(set)

    def _rebuild_sorted_arrays(self) -> None:
        min_pairs: list[tuple[float, str]] = []
        day_pairs: list[tuple[float, str]] = []
        invalidated: set[str] = set()
        for rid, e in self._entries_by_rid.items():
            if e.status != "active":
                invalidated.add(rid)
                continue
            if e.granularity == "minute":
                min_pairs.append((e.due_ts_epoch, rid))
            else:
                day_pairs.append((e.due_ts_epoch, rid))
        min_pairs.sort(key=lambda x: x[0])
        day_pairs.sort(key=lambda x: x[0])
        self._min_ts = [p[0] for p in min_pairs]
        self._min_rids = [p[1] for p in min_pairs]
        self._day_ts = [p[0] for p in day_pairs]
        self._day_rids = [p[1] for p in day_pairs]
        self._invalidated_ids = frozenset(invalidated)
        self._sorted_dirty = False

    @property
    def invalidated_ids(self) -> frozenset[str]:
        """Only confirmed invalidations, not active reminders outside the query window."""
        if self._sorted_dirty:
            self._rebuild_sorted_arrays()
        return self._invalidated_ids

    def _invalidate_matching(
        self,
        change: _Invalidation,
        explicit_targets: Sequence[str],
    ) -> int:
        """Synchronously invalidate prior active DueEntry items superseded/cancelled by a new record."""
        max_prev_ver = 0
        # 1. Explicit supersedes_ids / five4_target
        for tgt in explicit_targets:
            e = self._entries_by_rid.get(tgt)
            if e is not None and e.status == "active":
                e.status = change.status
                max_prev_ver = max(max_prev_ver, e.version)
                self._sorted_dirty = True

        # 2. Implicit topic/date match via inverted lookup
        toks = change.tokens
        cand_rids: set[str] = set()
        for t in toks:
            cand_rids.update(self._topic_to_rids.get(t, ()))
        for d in change.dates:
            cand_rids.update(self._date_to_rids.get(d, ()))

        for rid in cand_rids:
            e = self._entries_by_rid.get(rid)
            if e is None or e.status != "active":
                continue
            # Ignore expired commitments when resolving implicit references.
            if e.due_ts_epoch < change.epoch - 86400.0:
                continue
            overlap = toks & set(e.topic_tokens)
            date_match = e.due_date_iso in change.dates
            if len(overlap) >= 2 or (date_match and len(overlap) >= 1):
                e.status = change.status
                max_prev_ver = max(max_prev_ver, e.version)
                self._sorted_dirty = True
        return max_prev_ver

    def ingest_record(self, rec: Mapping[str, Any], *, parser: DueRowParser | None = None) -> DueEntry | None:
        """Replay one visible row. Only this snapshot owns mutable versions, matches and status."""
        rid = str(rec.get("id") or rec.get("record_id") or "")
        if not rid or rec.get("revoked") or rec.get("_REVOKED") or rec.get("authorized") is False:
            return None
        change, candidate, targets = (parser or DueRowParser()).prepare(rec)
        prev_ver = self._invalidate_matching(change, targets) if change is not None else 0

        if candidate is None:
            return None
        entry = DueEntry(**vars(candidate), record_id=rid, version=prev_ver + 1, status="active")
        self._entries_by_rid[rid] = entry
        for t in entry.topic_tokens:
            self._topic_to_rids[t].add(rid)
        self._date_to_rids[entry.due_date_iso].add(rid)
        self._sorted_dirty = True
        return entry

    def ingest_records(self, records: Sequence[Mapping[str, Any]], *, parser: DueRowParser | None = None) -> None:
        """Ingest one already-authorized prefix, in chronological order."""
        ordered = sorted(
            records,
            key=lambda r: (str(r.get("timestamp") or r.get("time") or ""), int(r.get("turn") or r.get("tid") or 0)),
        )
        parser = parser or DueRowParser()
        for rec in ordered:
            self.ingest_record(rec, parser=parser)
        self._rebuild_sorted_arrays()

    def query(
        self,
        now_dt: datetime,
        *,
        query_text: str = "",
        intraday_past_min: int = 15,
        intraday_future_min: int = 30,
        top_k: int = 3,
        revoked_ids: set[str] | frozenset[str] = frozenset(),
        include_conflict_dates: bool = True,
    ) -> list[tuple[DueEntry, str]]:
        """O(log N) range query returning at most Top-3 active due entries + formatted clue string."""
        if self._sorted_dirty:
            self._rebuild_sorted_arrays()

        now_epoch = now_dt.timestamp()
        suppress_due = bool(_EMOTIONAL_DISTRESS_RE.search(query_text or ""))
        hits: list[tuple[float, DueEntry, str]] = []
        seen_rids: set[str] = set()

        # 1. O(log N) Intraday minute-level range query: [now - 15m, now + 30m]
        if self._min_ts and not suppress_due:
            lo_ep = now_epoch - intraday_past_min * 60.0
            hi_ep = now_epoch + intraday_future_min * 60.0
            i_lo = bisect_left(self._min_ts, lo_ep)
            i_hi = bisect_right(self._min_ts, hi_ep)
            for idx in range(i_lo, i_hi):
                rid = self._min_rids[idx]
                if rid in revoked_ids or rid in seen_rids:
                    continue
                e = self._entries_by_rid[rid]
                if e.status != "active" or e.rec_ts_epoch > now_epoch:
                    continue
                diff_min = (e.due_ts_epoch - now_epoch) / 60.0
                prox = 1.0 / (1.0 + abs(diff_min) / 10.0)
                when_tag = f"约{int(round(diff_min))}分钟后到期" if diff_min > 0 else "已到点"
                clue = f"[{e.due_iso} (定时提醒/{when_tag})] {e.action_summary}"
                hits.append((2.0 + prox * e.confidence, e, clue))
                seen_rids.add(rid)

        # 2. O(log N) Date-level range query: exact today (now_dt.date())
        tz = now_dt.tzinfo or timezone.utc
        if self._day_ts and not suppress_due:
            today_start = datetime.combine(now_dt.date(), dt_time(0, 0), tzinfo=tz).timestamp() - 14 * 3600.0
            today_end = datetime.combine(now_dt.date(), dt_time(23, 59, 59), tzinfo=tz).timestamp() + 14 * 3600.0
            today_iso = now_dt.date().isoformat()
            i_lo = bisect_left(self._day_ts, today_start)
            i_hi = bisect_right(self._day_ts, today_end)
            for idx in range(i_lo, i_hi):
                rid = self._day_rids[idx]
                if rid in revoked_ids or rid in seen_rids:
                    continue
                e = self._entries_by_rid[rid]
                if e.status != "active" or e.rec_ts_epoch > now_epoch:
                    continue
                if e.due_date_iso == today_iso:
                    clue = f"[{e.due_date_iso} (今日事项)] {e.action_summary}"
                    hits.append((1.5 + e.confidence, e, clue))
                    seen_rids.add(rid)

        # 3. O(log N) Optional explicit future conflict dates mentioned in query_text
        if self._day_ts and include_conflict_dates and query_text:
            q_dates = [d for d in _resolve_dates_extended(query_text, now_dt) if d > now_dt.date()]
            for qd in q_dates[:3]:
                qd_iso = qd.isoformat()
                q_lo = datetime.combine(qd, dt_time(0, 0), tzinfo=tz).timestamp() - 14 * 3600.0
                q_hi = datetime.combine(qd, dt_time(23, 59, 59), tzinfo=tz).timestamp() + 14 * 3600.0
                i_lo = bisect_left(self._day_ts, q_lo)
                i_hi = bisect_right(self._day_ts, q_hi)
                for idx in range(i_lo, i_hi):
                    rid = self._day_rids[idx]
                    if rid in revoked_ids or rid in seen_rids:
                        continue
                    e = self._entries_by_rid[rid]
                    if e.status != "active" or e.rec_ts_epoch > now_epoch:
                        continue
                    if e.due_date_iso == qd_iso:
                        clue = f"[{e.due_date_iso} (日程冲突线索)] {e.action_summary}"
                        hits.append((1.2 + e.confidence, e, clue))
                        seen_rids.add(rid)

        hits.sort(key=lambda x: (-x[0], -x[1].rec_ts_epoch, x[1].record_id))
        return [(e, clue) for _, e, clue in hits[: max(1, top_k)]]


def apply_due_time_boost(
    index: DueTimeIndex,
    query: str,
    now: datetime | str | None,
    scores: Mapping[str, float],
) -> tuple[dict[str, float], dict[str, str]]:
    """Add up to three due records to the primary query's scores and date clues.

    Preserve the input map. Never substitute the machine clock when replaying
    history without a valid timestamp.
    """
    ranked = dict(scores)
    clues: dict[str, str] = {}
    clock = _parse_iso_dt(now)
    if clock is None or not 1 < clock.year < 9998:
        return ranked, clues
    peak = max(ranked.values(), default=1.0)
    for rank, (entry, clue) in enumerate(index.query(clock, query_text=query, top_k=3)):
        rid = entry.record_id
        ranked[rid] = max(ranked.get(rid, 0.0), peak + 0.50 - 0.01 * rank)
        clues[rid] = clue
    return ranked, clues
