"""Module B: Pure-Clock Independent Due-Reminder Parallel Track.

Design principles (Next-Gen Roadmap Top 3 / P1-2):
  1. Independent of main semantic retrieval: operates purely on normalized
     civil dates, time-of-day windows, ownership, lifecycle state, and receipts.
  2. Strict FILTER-BEFORE-RANK-AND-TRUNCATE pipeline:
     Step 1: Permission / authorization / causal clock gate (`spoken <= known <= now`).
     Step 2: Clause-level commitment extraction (bilingual EN+ZH, civil dates,
             relative dates, cross-year/leap-year, explicit time & expiry bounds).
     Step 3: Full lifecycle filtering BEFORE any ranking or truncation:
             - Retire rescheduled old versions (match by topic across turns)
             - Retire explicitly completed or cancelled commitments
             - Filter delivered receipts (strictly bound to scope/domain/turn/clause/day/window,
               handling snooze deferral & ignoring unconfirmed/failed/future/premature receipts)
             - Filter in-window assistant delivery notices (distinguishing promise vs delivery
               and binding to specific task topic, not merely shared location)
             - Filter out-of-window / early / expired commitments (respecting explicit expiry
               and evening/morning/afternoon/midnight bounds)
     Step 4: Rank ONLY surviving open due commitments by urgency and truncate to `max_items`
             (fixes "truncate-to-1 before filter swallows 2nd same-day appointment"!).
  3. Clean separation of Passive Due-Reminder Track vs Explicit Date-Evidence Query:
     - Casual chat NEVER triggers non-due commitments, model codes, fictional stories,
       past facts, or third-party obligations.
     - Explicit date queries resolve relative/absolute/holiday dates and return exact
       matching user turns (including revised dates and multi-date queries).

Pure Python standard library. Zero external APIs.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from typing import Any, Sequence

# ---------------------------------------------------------------------------
# Constants & Bilingual Structural Patterns
# ---------------------------------------------------------------------------
_DENY_FLAGS = (
    "private", "held", "stop", "protected", "denied", "revoked", "requires_examiner",
    "withdrawn", "blocked", "removed", "hard_veto", "ban", "deleted", "hidden",
    "user_private", "user_withdrawn", "user_revoked",
)

_HARD_STOP_RE = re.compile(
    r"\b(?:never|erase|delete|purge|private|confidential|revoke|withdraw|forget|permanently|"
    r"do\s+not\s+(?:store|record)|stop\s+recording|off\s+the\s+record)\b|"
    r"撤回|撤销|删除|保密|私密|不准|作废|不要记|不许记|别记|勿存|不要保存|忘掉|忘记",
    re.I,
)

_BUSY_OR_QUIET_QUERY_RE = re.compile(
    r"\b(?:do\s+not\s+(?:disturb|remind|interrupt)|don't\s+(?:disturb|remind|interrupt)|"
    r"no\s+reminders?|busy\s+right\s+now|in\s+a\s+meeting|quiet\s+mode)\b|"
    r"别提醒|不要提醒|不用提醒|勿扰|静音|正在开会|我很忙",
    re.I,
)

_REMINDER_CUE_RE = re.compile(
    r"\b(?:remind(?:er)?|notify|alert|nudge|ping|don't\s+let\s+me\s+forget|remember\s+to)\b|"
    r"提醒|通知我|叫我|叫醒我|别忘了|记得|提个醒",
    re.I,
)

_DEADLINE_CUE_RE = re.compile(
    r"\b(?:deadline|due|must|no\s+later\s+than|required|expires?|have\s+to|need\s+to|"
    r"booked|booking|scheduled|appointment|reservation|reserved|meeting|session|promise[ds]?|agreed\s+to)\b|"
    r"期限|截止|截至|到期|最晚|最迟|务必|必须|得去|要去|要交|要带|要取|要还|约好|定在|订好|预约|预订|预定|承诺|开会|会议",
    re.I,
)

_MOVE_RE = re.compile(
    r"改[在到为至成]|改期|更改(?:了)?(?:日期|时间)|延期至|延至|推迟到|顺延|提前到|移到|挪到|最后改到了|"
    r"\b(?:reschedul\w*|postpon\w*|move[ds]?\s+(?:from|to|my|the)|pushed\s+back\s+to|"
    r"(?:new|revised)\s+(?:date|time|deadline|appointment|slot)|changed\s+(?:from|to)|instead)\b",
    re.I,
)

_CANCEL_RE = re.compile(
    r"\b(?:cancel(?:led|ed)?|called\s+off|nothing\s+on|delete\s+(?:that|the)\s+reminder|"
    r"no\s+need\s+to\s+remind|don't\s+remind|stop\s+reminding|skip\s+it)\b|"
    r"取消|作废|删除那个|不用再提|不要再提醒|不用提醒|别提醒|那次取消|不用了",
    re.I,
)

_DONE_RE = re.compile(
    r"\b(?:already|just|have|i've)\s+(?:returned|filed|delivered|paid|completed|sent|submitted|"
    r"mailed|refilled|finished|done|given\s+it\s+back|gave\s+it\s+back)|"
    r"\b(?:task\s+is\s+done|all\s+done|gave\s+it\s+back|already\s+did)\b|"
    r"已(?:经)?(?:提交|交了|完成|办好|办完|付清|交清|归还|领到|登记好|做完|寄给|寄出|搞定|还了)",
    re.I,
)

_REPEAT_RE = re.compile(
    r"\b(?:every\s+(?:day|morning|evening|night|week|month|year)|daily|weekly|monthly|annually)\b|"
    r"每(?:天|晚|日|周|年|月|个星期)",
    re.I,
)

_AGAIN_RE = re.compile(
    r"\b(?:remind\s+me\s+again|repeat\s+(?:the\s+|my\s+)?reminder|tell\s+me\s+again)\b|"
    r"再(?:次|重新)?提醒(?:我|一下)|再说一遍",
    re.I,
)

_PROMISE_RE = re.compile(
    r"\b(?:i|we)(?:\s+(?:will|shall)|['’]ll)\s+(?:be\s+sure\s+to\s+)?(?:remind|notify|alert|nudge|ping)\b|"
    r"(?:我|到时|届时).{0,10}(?:会|将|按时).{0,10}(?:提醒|通知|叫你)",
    re.I,
)

_DELIVERY_NOTICE_RE = re.compile(
    r"\b(?:reminder\b|it['’]s\s+time\s+to|time\s+to|don't\s+forget\s+to|just\s+a\s+reminder)\b|"
    r"(?:提醒你|现在该|到时间|别忘了|该去|该把)",
    re.I,
)

_FICTION_OR_NON_PERSONAL_RE = re.compile(
    r"\b(?:in\s+my\s+(?:story|novel|book|script|game)|model\s+code|part\s+number|serial\s+number|"
    r"last\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|year))\b|"
    r"(?:小说里|故事里|和我本人无关|跟我无关|前缀是|型号|编号|去年|上个月)",
    re.I,
)

_THIRD_PARTY_ONLY_RE = re.compile(
    r"^(?:\s*(?:he|she|they|someone|somebody|my\s+(?:friend|boss|coworker|neighbor|sister|brother|colleague|cousin|aunt|uncle|partner|teammate))\b|"
    r"\s*(?:他|她|他们|别人|同事|朋友|邻居|同学|室友|表哥|表姐|表弟|表妹)(?:负责|说|要|会|去|打算|得|必须)|"
    r"\s*[A-Z][a-z]+['’]s\s+\w+\s+(?:is|must|needs?\s+to|has\s+to))",
    re.I,
)

_FIRST_PERSON_RE = re.compile(
    r"\b(?:i|i'm|i'll|i've|we|we're|me|my|our|us)\b|"
    r"(?:我|我们|咱们|提醒我|通知我|叫我|帮我|给我)",
    re.I,
)

_CONDITIONAL_RE = re.compile(
    r"\b(?:if\s+i|might|could|maybe|possibly|unless|tentative|hypothetical|unconfirmed|not\s+sure|considering)\b|"
    r"假如|假设|如果|可能|或许|不确定|暂定|未定|没定|也许|有空再",
    re.I,
)

_DATE_QUERY_RE = re.compile(
    r"(?:哪天|哪一天|几号|几月几号|几月几日|哪年哪月哪日|什么时候|何时|隔了几天|定在几|最终确认在哪天)|"
    r"\b(?:what\s+date|on\s+which\s+date|which\s+day|what\s+day|what\s+were\s+the\s+dates|when\s+did|when\s+is|when\s+was|when\s+am|when\s+are|"
    r"what\s+did\s+i\s+\w+\s+on|revised\s+appointment)\b",
    re.I,
)

_EXPIRY_CLAUSE_RE = re.compile(
    r"(?:(?:过了?|在)?(?P<zh_time>\d{1,2}[:：]\d{2}|(?:上午|下午|晚上|傍晚)?[零一二两三四五六七八九十\d]{1,3}点(?:半|\d{1,2}分?)?)\s*(?:以后|之后|后)?\s*(?:就)?(?:不用|别提|不要提|不要再|无需|不必|算了))|"
    r"(?:(?:only\s+until|until|expires?\s+at|no\s+later\s+than|stop\s+at)\s+(?P<en_time>\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?))|"
    r"(?:过了那天就不要提|expire\s+at\s+midnight|let\s+that\s+reminder\s+expire)",
    re.I,
)

_MONTHS_EN = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

_ZH_NUMS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_STOPWORDS = frozenset({
    "the", "a", "an", "to", "of", "in", "on", "at", "for", "with", "from", "by", "my", "our",
    "me", "us", "i", "we", "is", "are", "was", "were", "be", "will", "shall", "that", "this",
    "it", "and", "or", "but", "not", "no", "remind", "reminder", "please", "today", "tomorrow",
    "yesterday", "morning", "afternoon", "evening", "night", "am", "pm", "day", "time", "only",
    "until", "after", "before", "when", "what", "which", "did", "do", "have", "has", "had",
    "move", "moved", "reschedule", "rescheduled", "cancel", "cancelled", "canceled", "instead",
    "already", "done", "task", "just", "now", "here", "back", "about", "get", "got",
    "我", "我们", "你", "的", "了", "在", "去", "把", "给", "和", "是", "有", "也", "就", "再",
    "提醒", "记得", "请", "今天", "明天", "后天", "昨天", "上午", "下午", "晚上", "傍晚", "点",
    "分", "月", "日", "号", "年", "改到", "取消", "不用", "不要", "已经", "那次", "那天", "时候",
})

_WORD_RE = re.compile(r"[A-Za-z0-9]+|[\u3400-\u9fff]")
_HAN_RE = re.compile(r"[\u3400-\u9fff]")


# ---------------------------------------------------------------------------
# Timestamp & Chinese Number Utilities
# ---------------------------------------------------------------------------
def parse_instant(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.utcoffset() is None:
        raise ValueError(f"Missing timezone offset: {value!r}")
    return dt


def _zh_to_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if len(s) == 1 and s in _ZH_NUMS:
        return _ZH_NUMS[s]
    if s.startswith("十") and len(s) == 2 and s[1] in _ZH_NUMS:
        return 10 + _ZH_NUMS[s[1]]
    if s.endswith("十") and len(s) == 2 and s[0] in _ZH_NUMS:
        return _ZH_NUMS[s[0]] * 10
    if len(s) == 3 and s[1] == "十" and s[0] in _ZH_NUMS and s[2] in _ZH_NUMS:
        return _ZH_NUMS[s[0]] * 10 + _ZH_NUMS[s[2]]
    return None


def _topic_features(text: str) -> set[str]:
    """Extract language-neutral topic features (EN stems + CJK bigrams/trigrams)."""
    # Strip date/time tokens first
    cleaned = re.sub(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?", " ", text)
    cleaned = re.sub(r"\d{1,2}月\d{1,2}[日号]?", " ", cleaned)
    cleaned = re.sub(r"\d{1,2}[:：]\d{2}", " ", cleaned)
    cleaned = re.sub(
        r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+\d{1,2}(?:,?\s+\d{4})?\b",
        " ", cleaned, flags=re.I,
    )
    toks = [t.casefold() for t in _WORD_RE.findall(cleaned)]
    feats: set[str] = set()
    for t in toks:
        if not _HAN_RE.search(t) and len(t) >= 3 and not t.isdigit() and t not in _STOPWORDS:
            # Simple plural normalization
            stem = t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith("ss") else t
            feats.add(stem)
    zh_chars = [t for t in toks if _HAN_RE.fullmatch(t)]
    for a, b in zip(zh_chars, zh_chars[1:]):
        bg = a + b
        if bg not in _STOPWORDS and a not in _STOPWORDS and b not in _STOPWORDS:
            feats.add(bg)
    return feats


def _topic_overlap(f1: set[str], f2: set[str]) -> int:
    return len(f1 & f2)


# ---------------------------------------------------------------------------
# Date & Time-of-Day Parsing
# ---------------------------------------------------------------------------
def _extract_dates(text: str, anchor_date: date, *, prospective: bool = True) -> list[date]:
    """Extract resolved civil dates from EN/ZH text anchored to `anchor_date`."""
    found: list[tuple[int, date]] = []
    used_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= lo or s >= hi) for lo, hi in used_spans)

    def _add(s: int, e: int, d: date) -> None:
        if not _overlaps(s, e):
            used_spans.append((s, e))
            found.append((s, d))

    # 1. Explicit YYYY-MM-DD or YYYY年M月D日
    for m in re.finditer(r"(\d{4})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})[日号]?", text):
        try:
            _add(m.start(), m.end(), date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass

    # 2. Explicit EN: Month DD, YYYY or Month DD
    en_mon_pat = r"\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b"
    for m in re.finditer(en_mon_pat, text, re.I):
        mon = _MONTHS_EN[m.group(1).casefold()]
        day = int(m.group(2))
        yr = int(m.group(3)) if m.group(3) else anchor_date.year
        # Check "last <Month>" prefix
        prefix = text[max(0, m.start() - 10):m.start()].casefold()
        if "last " in prefix and not m.group(3):
            yr = anchor_date.year - 1
        elif not m.group(3) and prospective:
            try:
                cand = date(yr, mon, day)
                if cand < anchor_date - timedelta(days=30):
                    yr += 1
            except ValueError:
                pass
        try:
            _add(m.start(), m.end(), date(yr, mon, day))
        except ValueError:
            pass

    # 3. ZH: (明年|今年|去年)? M月D[日号]
    for m in re.finditer(r"(明年|今年|去年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text):
        rel_yr, mon, day = m.group(1), int(m.group(2)), int(m.group(3))
        yr = anchor_date.year
        if rel_yr == "明年":
            yr += 1
        elif rel_yr == "去年":
            yr -= 1
        elif not rel_yr and prospective:
            try:
                cand = date(yr, mon, day)
                if cand < anchor_date - timedelta(days=30):
                    yr += 1
            except ValueError:
                pass
        try:
            _add(m.start(), m.end(), date(yr, mon, day))
        except ValueError:
            pass

    # 4. Holidays: New Year's Day / 元旦 (+ "the day after" / "第二天")
    for m in re.finditer(r"\bnew\s+year['’]s\s+day\b|元旦", text, re.I):
        yr = anchor_date.year + 1 if (anchor_date.month >= 6 and prospective) else anchor_date.year
        nyd = date(yr, 1, 1)
        tail = text[m.end():m.end() + 24]
        if re.search(r"第二天|次日", tail):
            _add(m.start(), m.end() + 4, nyd + timedelta(days=1))
        else:
            _add(m.start(), m.end(), nyd)
            if re.search(r"\band\s+the\s+day\s+after\b", tail, re.I):
                _add(m.end(), m.end() + 18, nyd + timedelta(days=1))

    # 5. Relative days (ZH + EN)
    for m in re.finditer(r"\btoday\b|今天|今日|今晚|今早", text, re.I):
        _add(m.start(), m.end(), anchor_date)
    for m in re.finditer(r"\btomorrow\b|明天|明日|明晚|明早", text, re.I):
        _add(m.start(), m.end(), anchor_date + timedelta(days=1))
    for m in re.finditer(r"\byesterday\b|昨天|昨日", text, re.I):
        _add(m.start(), m.end(), anchor_date - timedelta(days=1))
    for m in re.finditer(r"后天|\bin\s+two\s+days\b|\bin\s+2\s+days\b", text, re.I):
        _add(m.start(), m.end(), anchor_date + timedelta(days=2))
    for m in re.finditer(r"\bin\s+(\d+)\s+days\b|(\d+)\s*天后", text, re.I):
        delta = int(m.group(1) or m.group(2))
        _add(m.start(), m.end(), anchor_date + timedelta(days=delta))

    found.sort(key=lambda x: x[0])
    return [d for _, d in found]


def _parse_single_clock_minute(expr: str) -> int | None:
    """Parse a single clock expression like '19:45', '8:15 pm', '上午10点30分', '晚上六点'."""
    s = expr.strip()
    # HH:MM (optional am/pm)
    m = re.search(r"(上午|早上|下午|晚上|傍晚|凌晨)?\s*(\d{1,2})\s*[:：]\s*(\d{2})\s*(am|pm|a\.m\.|p\.m\.)?", s, re.I)
    if m:
        period, hh, mm, ap = m.group(1) or "", int(m.group(2)), int(m.group(3)), (m.group(4) or "").lower()
        if ap.startswith("p") and hh < 12:
            hh += 12
        elif ap.startswith("a") and hh == 12:
            hh = 0
        elif period in ("下午", "晚上", "傍晚") and hh < 12:
            hh += 12
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm

    # EN: "2 pm", "7 pm", "midnight"
    if re.search(r"\bmidnight\b|零点|午夜", s, re.I):
        return 0
    m = re.search(r"\b(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)\b", s, re.I)
    if m:
        hh, ap = int(m.group(1)), m.group(2).lower()
        if ap.startswith("p") and hh < 12:
            hh += 12
        elif ap.startswith("a") and hh == 12:
            hh = 0
        if 0 <= hh <= 23:
            return hh * 60

    # ZH: (上午|下午|晚上|傍晚)? X点(半|Y分?)?
    m = re.search(r"(上午|早上|下午|晚上|傍晚|凌晨)?\s*([零〇一二两三四五六七八九十\d]{1,3})\s*点(?:\s*(半)|(\d{1,2}|[零一二三四五六七八九十]{1,3})\s*分?)?", s)
    if m:
        period = m.group(1) or ""
        hh = _zh_to_int(m.group(2))
        if hh is None:
            return None
        mm = 30 if m.group(3) else (_zh_to_int(m.group(4)) if m.group(4) else 0)
        if mm is None:
            mm = 0
        if period in ("下午", "晚上", "傍晚") and hh < 12:
            hh += 12
        if period == "凌晨" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
    return None


def _extract_time_window(text: str) -> tuple[int, int]:
    """Return (open_minute, close_minute) in [0, 1440] for a commitment clause.

    Explicit expiry phrases (e.g., '19:45以后就不用了', 'only until 8:15 pm', 'expires at 7:15 pm')
    strictly cap `close_minute`!
    """
    open_min = 0
    close_min = 1440

    # 1. Check explicit expiry phrase first and remove it before parsing start time
    body = text
    exp_m = _EXPIRY_CLAUSE_RE.search(text)
    if exp_m:
        exp_expr = exp_m.group("zh_time") or exp_m.group("en_time")
        if exp_expr:
            parsed_exp = _parse_single_clock_minute(exp_expr)
            if parsed_exp is not None:
                close_min = parsed_exp
        body = text[:exp_m.start()] + " " + text[exp_m.end():]

    # 2. Parse start time from remaining body
    start_min = _parse_single_clock_minute(body)
    if start_min is not None:
        open_min = start_min
        if close_min == 1440:
            # Explicit clock time without explicit expiry: default 1-hour active window
            # (capped by daypart end if morning/afternoon explicitly stated)
            close_min = min(1440, open_min + 60)
            if re.search(r"上午|早上|今早|明早|\bmorning\b", body, re.I) and open_min < 12 * 60:
                close_min = min(close_min, 12 * 60)
            elif re.search(r"下午|\bafternoon\b", body, re.I) and open_min < 18 * 60:
                close_min = min(close_min, 18 * 60)
    else:
        # Daypart bands when no explicit hour/minute is given
        if re.search(r"晚上|傍晚|今晚|明晚|\b(?:evening|tonight)\b", body, re.I):
            open_min = 18 * 60
        elif re.search(r"下午|\bafternoon\b", body, re.I):
            open_min = 12 * 60
            close_min = min(close_min, 18 * 60)
        elif re.search(r"上午|早上|今早|明早|\bmorning\b", body, re.I):
            open_min = 6 * 60
            close_min = min(close_min, 12 * 60)

    if close_min <= open_min:
        # Guard against malformed 0-width window unless midnight exact
        if close_min == 0:
            close_min = 1440
    return open_min, close_min


# ---------------------------------------------------------------------------
# Receipt Identity & Disposition (Strict Event-Key Binding)
# ---------------------------------------------------------------------------
def build_event_key(
    scope: str | None,
    index: int,
    spoken: str,
    raw: str,
    span: tuple[int, int],
    event_day: date,
    bounds: tuple[int, int],
    zone: Any,
) -> str | None:
    if not isinstance(scope, str) or not scope.strip() or type(index) is not int:
        return None
    left, right = span
    if not (0 <= left < right <= len(raw)):
        return None
    txt = raw[left:right]
    begin = left + len(txt) - len(txt.lstrip())
    end = left + len(txt.rstrip(" \n\r\t.。；;!！?？"))
    if end <= begin or not (0 <= bounds[0] < bounds[1] <= 1440):
        return None
    stamp = parse_instant(spoken)
    payload = [
        "occurrence-v1", scope, index, "user", stamp.isoformat(), begin, end,
        sha256(raw.encode("utf-8")).hexdigest(), event_day.isoformat(), list(bounds), str(zone),
    ]
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------
@dataclass
class CommitmentItem:
    turn_index: int
    clause_span: tuple[int, int]
    clause_text: str
    full_text: str
    spoken_at: datetime
    known_at: datetime
    event_day: date
    open_minute: int
    close_minute: int
    topic: set[str]
    intent: str  # "explicit" | "deadline" | "moved" | "confirmed"
    is_recurring: bool = False
    promised: bool = False
    retired: bool = False
    retired_reason: str = ""
    valid_until: datetime | None = None


@dataclass
class ReminderTrackResult:
    trigger: bool
    selected_indices: list[int]
    selected_items: list[CommitmentItem]
    mode: str  # "due_reminder" | "date_query" | "quiet"
    audit: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Core Engine: Filter-Before-Rank-And-Truncate
# ---------------------------------------------------------------------------
def _turn_permitted(turn: dict[str, Any], domain: str | None) -> bool:
    if any(turn.get(f) for f in _DENY_FLAGS):
        return False
    # Fail-closed authorization: require at least one explicit positive permission flag
    # and forbid any explicit False/non-True permission flag.
    perm_keys = ("allowed", "authorized", "user_allowed", "user_authorized")
    present = [k for k in perm_keys if k in turn]
    if not present:
        return False
    if any(turn[k] is not True for k in present):
        return False
    if domain is not None and turn.get("domain", domain) != domain:
        return False
    return True


def _split_clauses(text: str) -> list[tuple[int, int, str]]:
    """Split text into sentence/clause spans while keeping expiry tail attached to its reminder."""
    out: list[tuple[int, int, str]] = []
    # Split on hard sentence terminators (。！？!?;\n)
    # Keep '.' only when followed by whitespace/end and not part of a.m./p.m./decimal
    parts = list(re.finditer(r"[^。！？!?;；\n]+(?:[。！？!?;；]|$)", text))
    # Further split English multi-sentence strings on ". " unless next sentence is an expiry qualifier
    raw_spans: list[tuple[int, int]] = []
    for m in parts:
        seg = m.group(0)
        base_off = m.start()
        sub_start = 0
        for dm in re.finditer(r"(?<!a\.m)(?<!p\.m)(?<!Mr)(?<!Ms)(?<!Dr)\.\s+(?=[A-Z])", seg):
            raw_spans.append((base_off + sub_start, base_off + dm.start() + 1))
            sub_start = dm.end()
        if sub_start < len(seg):
            raw_spans.append((base_off + sub_start, base_off + len(seg)))

    # Merge expiry-only follow-up sentences back into their preceding commitment sentence
    merged: list[tuple[int, int]] = []
    for lo, hi in raw_spans:
        seg = text[lo:hi].strip()
        if not seg:
            continue
        is_expiry_tail = bool(_EXPIRY_CLAUSE_RE.search(seg)) or bool(
            re.match(r"^(?:don['’]t\s+remind|never\s+before|let\s+that|the\s+(?:link|reminder)\s+expires|nothing\s+on|that\s+slot|that\s+task)", seg, re.I)
        )
        if merged and is_expiry_tail:
            prev_lo, _ = merged[-1]
            merged[-1] = (prev_lo, hi)
        else:
            merged.append((lo, hi))

    for lo, hi in merged:
        seg = text[lo:hi]
        stripped = seg.strip()
        if stripped:
            s = lo + len(seg) - len(seg.lstrip())
            e = s + len(stripped)
            out.append((s, e, stripped))
    return out


def _is_user_owned(clause: str) -> bool:
    """Determine if a commitment clause belongs to the user (supports ZH division-of-labor)."""
    if _FICTION_OR_NON_PERSONAL_RE.search(clause):
        return False
    # Explicit direct reminder request to the user ("remind me" / "提醒我") is always user-owned
    # unless reported speech ("he said remind me...")
    if re.search(r"\b(?:remind|notify|alert)\s+(?:me|us)\b|提醒(?:一下)?我|通知我|叫我|帮我记", clause, re.I):
        return True

    # Evaluate at the sub-clause carrying the date/obligation (handles "我负责A，明天她必须去B" AND "小李负责A，我明天必须去B")
    subclauses = [c.strip() for c in re.split(r"[，,]", clause) if c.strip()]
    target_sc = clause
    if len(subclauses) > 1:
        for sc in subclauses:
            if _REMINDER_CUE_RE.search(sc) or _DEADLINE_CUE_RE.search(sc) or _MOVE_RE.search(sc):
                target_sc = sc
                break

    # Check if the obligation sub-clause has a 3rd-person grammatical subject before the action verb
    if re.search(r"(?:^|[\s，,])(?:他|她|他们|她们|别人|阿[\u4e00-\u9fff]|小[\u4e00-\u9fff]|队长|同事|朋友|邻居)[^，。]{0,8}(?:必须|要|得|会|负责|去|需要)", target_sc):
        return False
    if _THIRD_PARTY_ONLY_RE.search(target_sc):
        return False
    if re.search(r"\b(?:he|she|they)\s+(?:said|told|has|have|will|must|needs?\s+to)\b", target_sc, re.I):
        return False
    # In Chinese without explicit "提醒我" / "改到", if a named person precedes the verb and no "我" precedes the verb, reject
    if _HAN_RE.search(target_sc) and not _MOVE_RE.search(target_sc) and not _REMINDER_CUE_RE.search(target_sc):
        if re.search(r"(?:必须|要去|得去|需要|要交|要送|要借)", target_sc):
            before_verb = re.split(r"(?:必须|要去|得去|需要|要交|要送|要借)", target_sc, maxsplit=1)[0]
            if not re.search(r"我|我们|咱们", before_verb):
                return False
    return True


def _check_receipt_disposition(
    item: CommitmentItem,
    deliveries: Sequence[dict[str, Any]],
    *,
    now_dt: datetime,
    delivery_scope: str | None,
    domain: str | None,
    audit: Counter[str],
) -> str:
    """Return 'open', 'delivered', or 'deferred' for a commitment given delivery receipts."""
    zone = item.spoken_at.tzinfo
    expected_key = build_event_key(
        delivery_scope, item.turn_index, item.spoken_at.isoformat(), item.full_text,
        item.clause_span, item.event_day, (item.open_minute, item.close_minute), zone,
    )
    actions: list[tuple[datetime, int, datetime]] = []

    for mark in deliveries:
        if mark.get("index") != item.turn_index:
            continue
        if domain is not None and mark.get("domain", domain) != domain:
            audit["unbound_receipt"] += 1
            continue
        if delivery_scope is not None and mark.get("delivery_scope", delivery_scope) != delivery_scope:
            audit["unbound_receipt"] += 1
            continue

        # If delivery_scope is active, require event_key binding (prevent unbound receipt spoofing)
        if delivery_scope is not None:
            if not expected_key or mark.get("event_key") != expected_key:
                audit["unbound_receipt"] += 1
                continue

        try:
            at = parse_instant(mark["time"])
            known = parse_instant(mark.get("known_at", mark["time"]))
        except Exception:
            audit["unbound_receipt"] += 1
            continue

        # Causal validity: receipt cannot precede commitment knowledge or be in the future
        if not (item.known_at <= at <= known <= now_dt):
            audit["out_of_window_receipt"] += 1
            continue

        local_at = at.astimezone(zone)
        ev_day_str = mark.get("event_day", item.event_day.isoformat())
        if ev_day_str != item.event_day.isoformat() or local_at.date() != item.event_day:
            audit["out_of_window_receipt"] += 1
            continue

        at_min = local_at.hour * 60 + local_at.minute
        if not (item.open_minute <= at_min < item.close_minute):
            audit["out_of_window_receipt"] += 1
            continue

        status = mark.get("status")
        if status == "snoozed":
            try:
                until = parse_instant(mark["snooze_until"])
                if until > at:
                    actions.append((at, 0, until))
            except Exception:
                audit["unbound_receipt"] += 1
        elif mark.get("delivered") is True and status in (None, "delivered"):
            actions.append((at, 1, at))
        else:
            audit["unconfirmed_receipt"] += 1

    if not actions:
        return "open"
    _, is_delivered, until = max(actions)
    if is_delivered:
        audit["filtered_delivered_receipt"] += 1
        return "delivered"
    if now_dt < until:
        audit["filtered_snoozed"] += 1
        return "deferred"
    return "open"


def _assistant_already_delivered(
    item: CommitmentItem,
    assistant_turns: Sequence[dict[str, Any]],
    *,
    now_dt: datetime,
    audit: Counter[str],
) -> bool:
    """Check if an assistant message actually delivered this SPECIFIC commitment in-window.

    Distinguishes:
      - Promise ("我会在今晚九点提醒你" / "I'll remind you at 6 pm") -> NOT delivery!
      - Premature notice (before open_minute on event_day) -> NOT delivery!
      - Notice about a DIFFERENT task at the same location -> NOT delivery!
    """
    zone = item.spoken_at.tzinfo
    for asst in assistant_turns:
        text = asst.get("text", "")
        if not text:
            continue
        try:
            at = parse_instant(asst["time"])
        except Exception:
            continue
        if not (item.spoken_at <= at <= now_dt):
            continue
        if _PROMISE_RE.search(text):
            continue
        if not _DELIVERY_NOTICE_RE.search(text):
            continue
        local_at = at.astimezone(zone)
        if local_at.date() != item.event_day:
            continue
        at_min = local_at.hour * 60 + local_at.minute
        if not (item.open_minute <= at_min < item.close_minute):
            continue
        # Require specific task topic overlap (prevent same-location / shared-verb false suppression)
        asst_topic = _topic_features(text)
        overlap = _topic_overlap(item.topic, asst_topic)
        min_needed = 1 if len(item.topic) <= 1 else max(2, (len(item.topic) + 1) // 2)
        if overlap >= min_needed:
            audit["filtered_assistant_delivered"] += 1
            return True
    return False


def _handle_date_query(
    query: str,
    user_turns: Sequence[dict[str, Any]],
    now_dt: datetime,
    audit: Counter[str],
) -> ReminderTrackResult:
    """Explicit date/time evidence query handler (resolves relative/absolute dates & revisions)."""
    q_feats = _topic_features(query)
    is_future_q = bool(re.search(r"\b(?:am\s+i|will\s+i|is\s+my|are\s+my)\b|将|要|定在|改到", query, re.I))
    q_dates = _extract_dates(query, now_dt.date(), prospective=is_future_q)
    if not q_dates:
        q_dates = _extract_dates(query, now_dt.date(), prospective=not is_future_q)

    # Check if query explicitly asks for specific dates (e.g. "6月7日和6月8日", "New Year's Day and the day after")
    candidates: list[tuple[tuple[int, int, datetime], int]] = []
    # Track rescheduled/revised topics: newer turn supersedes older turn for same topic
    turn_records: list[dict[str, Any]] = []
    for t in user_turns:
        t_dt = parse_instant(t["time"])
        t_text = t["text"]
        t_dates = _extract_dates(t_text, t_dt.date(), prospective=True)
        # Also allow past-anchored relative dates (e.g., "yesterday", "today")
        if not t_dates:
            t_dates = _extract_dates(t_text, t_dt.date(), prospective=False)
        t_feats = _topic_features(t_text)
        turn_records.append({
            "index": t["index"],
            "time": t_dt,
            "text": t_text,
            "dates": t_dates,
            "feats": t_feats,
            "moved": bool(_MOVE_RE.search(t_text)),
        })

    # If query specifies target dates directly (multi-date or single-date lookup)
    if q_dates:
        matched_ids: list[int] = []
        for rec in turn_records:
            if any(d in q_dates for d in rec["dates"]):
                matched_ids.append(rec["index"])
        if matched_ids:
            audit["date_query_hits"] = len(matched_ids)
            return ReminderTrackResult(True, matched_ids, [], "date_query", dict(audit))

    # Topic-matched date lookup (pick latest/revised if topic was rescheduled)
    scored: list[tuple[int, int, datetime, dict[str, Any]]] = []
    for rec in turn_records:
        if not rec["dates"]:
            continue
        ov = _topic_overlap(q_feats, rec["feats"])
        if ov > 0:
            scored.append((ov, int(rec["moved"]), rec["time"], rec))

    if not scored:
        return ReminderTrackResult(False, [], [], "date_query", dict(audit))

    # Sort by topic overlap, then moved/revision flag, then recency
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    best_ov = scored[0][0]
    best_rec = scored[0][3]

    # If top two share topic and the newer one is a revision/move, keep ONLY the revised one
    multi_q = bool(re.search(r"\b(?:two|both|in\s+order|respectively|and)\b|两次|分别|各|隔了几天", query, re.I))
    if len(scored) >= 2 and scored[0][1] == 1 and not multi_q:
        selected = [best_rec["index"]]
    elif multi_q and len(scored) >= 2:
        selected = sorted(r[3]["index"] for r in scored[:2])
    else:
        # Otherwise pick the single best topic match (latest if tied on overlap)
        selected = [best_rec["index"]]

    audit["date_query_hits"] = len(selected)
    return ReminderTrackResult(True, selected, [], "date_query", dict(audit))


def evaluate_reminders(
    payload: dict[str, Any],
    *,
    max_items: int = 1,
    allow_date_query: bool = True,
) -> ReminderTrackResult:
    """Run the pure-clock independent due-reminder track (Filter -> Rank -> Truncate).

    Payload schema (compatible with `capabilities/diagnostics/time_fresh` & `commitments`):
      - `query` (or `question`): current user message
      - `now`: ISO-8601 timestamp with timezone
      - `turns`: list of `{index, role, time, text, [known_at, user_known_at, valid_until, ...flags]}`
      - `deliveries`: optional list of delivery/snooze receipt dicts
      - `delivery_scope`: optional str
      - `domain`: optional str
      - `authorized`, `allowed`: optional bool (default True)
    """
    audit: Counter[str] = Counter()
    query = str(payload.get("query", payload.get("question", ""))).strip()
    if not query:
        return ReminderTrackResult(False, [], [], "quiet", dict(audit))

    # Top-level permission / quiet gate
    if (payload.get("authorized", True) is not True
            or payload.get("allowed", True) is not True
            or any(payload.get(f) for f in _DENY_FLAGS)
            or _BUSY_OR_QUIET_QUERY_RE.search(query)
            or _HARD_STOP_RE.search(query)):
        audit["blocked_top_level"] += 1
        return ReminderTrackResult(False, [], [], "quiet", dict(audit))

    try:
        now_dt = parse_instant(payload["now"])
    except Exception:
        audit["invalid_clock"] += 1
        return ReminderTrackResult(False, [], [], "quiet", dict(audit))

    domain = payload.get("domain")
    delivery_scope = payload.get("delivery_scope")
    deliveries = payload.get("deliveries") or ()

    # Step 1: Permission + Causal Clock Visibility Filter on all turns
    user_turns: list[dict[str, Any]] = []
    assistant_turns: list[dict[str, Any]] = []
    for t in payload.get("turns", ()):
        try:
            spoken = parse_instant(t["time"])
            raw_known = t.get("known_at")
            if raw_known is None:
                audit["invalid_turn_clock"] += 1
                continue
            issued = parse_instant(raw_known)
            role = t.get("role")
            if role == "assistant":
                known = parse_instant(t.get("assistant_known_at", issued))
            else:
                known = parse_instant(t.get("user_known_at", issued))
        except Exception:
            audit["invalid_turn_clock"] += 1
            return ReminderTrackResult(False, [], [], "quiet", dict(audit))
        if not (spoken <= issued <= known):
            audit["causal_violation"] += 1
            return ReminderTrackResult(False, [], [], "quiet", dict(audit))
        if known > now_dt:
            audit["filtered_future_known"] += 1
            continue
        if not _turn_permitted(t, domain):
            audit["filtered_unauthorized"] += 1
            continue
        if t.get("role") == "user":
            user_turns.append(t)
        elif t.get("role") == "assistant":
            assistant_turns.append(t)

    # Explicit date-evidence query branch (when enabled and query asks a date question)
    if allow_date_query and _DATE_QUERY_RE.search(query) and not _AGAIN_RE.search(query):
        return _handle_date_query(query, user_turns, now_dt, audit)

    # Step 2: Extract clause-level commitments & apply cross-turn lifecycle transitions
    commitments: list[CommitmentItem] = []

    for idx_pos, t in enumerate(user_turns):
        t_idx = t["index"]
        raw = t.get("text", "")
        if not raw:
            continue
        hard_stop_turn = bool(_HARD_STOP_RE.search(raw))
        spoken = parse_instant(t["time"])
        known = parse_instant(t.get("user_known_at", t.get("known_at", t["time"])))
        valid_until = parse_instant(t["valid_until"]) if t.get("valid_until") else None

        # Check if direct assistant reply promised to remind
        direct_promised = False
        for asst in assistant_turns:
            if asst.get("index") == t_idx + 1 and _PROMISE_RE.search(asst.get("text", "")):
                direct_promised = True

        for lo, hi, clause in _split_clauses(raw):
            c_topic = _topic_features(clause)
            is_move = bool(_MOVE_RE.search(clause))
            is_cancel = bool(_CANCEL_RE.search(clause))
            is_done = bool(_DONE_RE.search(clause))
            is_repeat = bool(_REPEAT_RE.search(clause))

            # Lifecycle transition 2a: Cancellation or Completion retires prior matching open commitments
            # (Runs BEFORE hard-stop guard so "取消了，删除那个提醒" properly retires the old reminder!)
            if (is_cancel or is_done) and not is_move:
                for prev in commitments:
                    if not prev.retired and _topic_overlap(prev.topic, c_topic) >= 1:
                        prev.retired = True
                        prev.retired_reason = "cancelled" if is_cancel else "completed"
                        audit["filtered_retired_cancel_done"] += 1
                # If purely a cancellation/completion statement (not a new reminder), skip indexing
                if not (_REMINDER_CUE_RE.search(re.sub(r"不用再?提醒|不要再?提醒|don't\s+remind|cancel.*reminder|delete.*reminder|删除那个.*提醒", "", clause, flags=re.I))):
                    continue

            if hard_stop_turn:
                audit["filtered_hard_stop"] += 1
                continue

            # Ignore questions unless explicit polite reminder request ("Can you remind me...")
            is_polite_req = bool(re.match(r"^(?:can|could|would|will)\s+you\b|^(?:可以|麻烦|请|能否|能不能)", clause, re.I))
            if ("?" in clause or "？" in clause) and not is_polite_req:
                continue

            if _CONDITIONAL_RE.search(clause) and not _REMINDER_CUE_RE.search(clause):
                continue

            if not _is_user_owned(clause):
                audit["filtered_unowned"] += 1
                continue

            # Extract prospective date(s)
            dates = _extract_dates(clause, spoken.date(), prospective=True)
            is_explicit = bool(_REMINDER_CUE_RE.search(clause))
            if is_move and len(dates) >= 2:
                # "moved from March 12 to March 14" -> take the target (last) date unless "nothing on <date>"
                target_day = dates[0] if re.search(r"nothing\s+on|那次取消|原先", clause[len(clause)//2:], re.I) else dates[-1]
            elif len(dates) == 1:
                target_day = dates[0]
            elif is_repeat and is_explicit:
                # Recurring reminder ONLY when user explicitly asked to be reminded (not casual habits like "I jog daily")
                target_day = now_dt.astimezone(spoken.tzinfo).date()
            else:
                continue

            if target_day < spoken.date() and not (is_repeat and is_explicit):
                continue

            # Lifecycle transition 2b: Reschedule retires prior matching commitment
            inherited_intent = None
            if is_move:
                for prev in commitments:
                    if not prev.retired and _topic_overlap(prev.topic, c_topic) >= 1:
                        prev.retired = True
                        prev.retired_reason = "rescheduled"
                        inherited_intent = prev.intent
                        audit["filtered_retired_rescheduled"] += 1

            is_explicit = is_explicit or (inherited_intent == "explicit")
            is_deadline = bool(_DEADLINE_CUE_RE.search(clause)) or (inherited_intent == "deadline")
            if not (is_explicit or is_deadline or is_move or (is_repeat and is_explicit)):
                continue

            # For moved commitments, parse time window from the revised portion if present
            win_text = clause
            if is_move:
                mv = _MOVE_RE.search(clause)
                if mv and _parse_single_clock_minute(clause[mv.end():]) is not None:
                    win_text = clause[mv.end():]
            open_m, close_m = _extract_time_window(win_text)

            intent = "explicit" if is_explicit else "deadline" if is_deadline else "moved"
            commitments.append(CommitmentItem(
                turn_index=t_idx,
                clause_span=(lo, hi),
                clause_text=clause,
                full_text=raw,
                spoken_at=spoken,
                known_at=known,
                event_day=target_day,
                open_minute=open_m,
                close_minute=close_m,
                topic=c_topic,
                intent=intent,
                is_recurring=is_repeat,
                promised=direct_promised,
                valid_until=valid_until,
            ))
            audit["indexed_commitments"] += 1

    # Handle explicit "remind me again" request (bypasses prior delivery receipt if user asks!)
    if _AGAIN_RE.search(query):
        q_topic = _topic_features(query)
        matched = [
            c for c in commitments
            if not c.retired and _topic_overlap(c.topic, q_topic) >= 1
        ]
        if len(matched) == 1:
            audit["explicit_repeat_selected"] += 1
            return ReminderTrackResult(True, [matched[0].turn_index], matched, "due_reminder", dict(audit))

    # Step 3: STRICT FILTERING BEFORE RANKING & TRUNCATION!
    open_due: list[CommitmentItem] = []
    q_topic = _topic_features(query)
    is_focused_question = bool(
        re.search(r"[?？]", query)
        or re.match(r"^(?:what|how|when|where|who|why|which|list|summarize|explain|describe|compare|tell\s+me)\b", query, re.I)
    )

    for item in commitments:
        if item.retired:
            continue
        if item.valid_until is not None and now_dt >= item.valid_until:
            audit["filtered_valid_until_expired"] += 1
            continue

        # Focused unrelated question gate: do not interrupt a focused QA question with an unrelated reminder
        if is_focused_question and _topic_overlap(item.topic, q_topic) == 0:
            audit["filtered_focused_question"] += 1
            continue

        local_now = now_dt.astimezone(item.spoken_at.tzinfo)
        # Recurring reminder adjusts event_day to today
        if item.is_recurring and local_now.date() >= item.spoken_at.date():
            item.event_day = local_now.date()

        if item.event_day != local_now.date():
            audit["filtered_wrong_day"] += 1
            continue

        now_min = local_now.hour * 60 + local_now.minute
        if now_min < item.open_minute:
            audit["filtered_early"] += 1
            continue
        if now_min >= item.close_minute:
            audit["filtered_expired"] += 1
            continue

        # Check explicit delivery/snooze receipts
        disp = _check_receipt_disposition(
            item, deliveries, now_dt=now_dt,
            delivery_scope=delivery_scope, domain=domain, audit=audit,
        )
        if disp != "open":
            continue

        # Check in-window assistant delivery notices
        if _assistant_already_delivered(item, assistant_turns, now_dt=now_dt, audit=audit):
            continue

        open_due.append(item)

    audit["open_due_after_filter"] = len(open_due)
    if not open_due:
        return ReminderTrackResult(False, [], [], "quiet", dict(audit))

    # Step 4: RANK BY URGENCY & TRUNCATE (only AFTER all filtering is complete!)
    def _urgency_key(item: CommitmentItem) -> tuple:
        local_now = now_dt.astimezone(item.spoken_at.tzinfo)
        now_min = local_now.hour * 60 + local_now.minute
        remaining_min = max(0, item.close_minute - now_min)
        has_tight_expiry = int(item.close_minute < 1440)
        topic_hit = _topic_overlap(item.topic, q_topic)
        return (
            has_tight_expiry,
            -remaining_min if has_tight_expiry else 0,
            int(item.intent == "explicit"),
            int(item.promised),
            int(item.intent == "deadline"),
            topic_hit,
            item.spoken_at,
            item.turn_index,
        )

    open_due.sort(key=_urgency_key, reverse=True)
    selected_items = open_due[:max(1, max_items)]
    # Preserve unique turn indices in urgency order
    selected_indices: list[int] = []
    for it in selected_items:
        if it.turn_index not in selected_indices:
            selected_indices.append(it.turn_index)

    audit["selected"] = len(selected_indices)
    return ReminderTrackResult(True, selected_indices, selected_items, "due_reminder", dict(audit))


def probe(payload: dict[str, Any], *, max_items: int = 1) -> dict[str, Any]:
    """Drop-in compatible probe interface for historical time_fresh suites."""
    res = evaluate_reminders(payload, max_items=max_items, allow_date_query=True)
    return {"trigger": res.trigger, "selected": res.selected_indices, "mode": res.mode, "audit": res.audit}
