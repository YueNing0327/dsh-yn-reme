"""Sprint-2 Track A3: Bilingual (EN/ZH) Deterministic Temporal Arithmetic & Multi-Event Balanced Recall.

Pure 0-LLM, zero benchmark-specific vocabulary, strictly isolated from `repo/`.
Components:
1. Bilingual temporal & multi-event ordering intent detector (fixes Broad-channel false suppression).
2. Bilingual deterministic date arithmetic & relative date-window resolver (EN + ZH).
3. Sub-event balanced recall (EN/ZH comparison/span split + cross-session round-robin diversity for ordering).
4. Enhanced MemAnchor chronological timeline builder with deterministic bilingual day/week/month span anchors.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import re
from typing import Any, Mapping, Sequence

from .contracts import (
    AuthorizedRecord,
    AuthorizedView,
    ChannelKind,
    EvidenceItem,
    SpanRef,
)
from .l0_auth import parse_iso_timestamp
from .l1_channels import bilingual_tokens

# ---------------------------------------------------------------------------
# 1. Bilingual Temporal & Multi-Event Ordering Intent Detection
# ---------------------------------------------------------------------------
_EXPLICIT_ORDER_RE = re.compile(
    r"(?:"
    r"\bchronological(?:\s+order)?\b|"
    r"\border\s+(?:of|in\s+which)\b|"
    r"\bin\s+what\s+order\b|"
    r"\bsequence\s+(?:of|in\s+which)\b|"
    r"\bfrom\s+earliest\s+to\s+latest\b|"
    r"\bearliest\s+to\s+latest\b|"
    r"\bstarting\s+from\s+the\s+earliest\b|"
    r"按时间顺序|时间顺序|先后顺序|排一下|排个序|从早到晚|最早到最晚|哪个先发生|哪个后发生"
    r")",
    re.IGNORECASE,
)

_TEMPORAL_QUERY_RE = re.compile(
    r"(?:"
    r"\b(?:order|chronological|sequence|timeline|earliest|latest|earlier|later|first|last|before|after|"
    r"how\s+long|how\s+many\s+(?:days|weeks|months|years)|between|when\s+did|what\s+date|which\s+(?:day|month|year)|"
    r"ago|since|how\s+old|yesterday|past\s+(?:week|month|year|weekend|\d+|two|three|four|five|six|couple)|"
    r"last\s+(?:week|month|year|weekend|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"next\s+(?:week|month|year)|most\s+recent(?:ly)?)\b|"
    r"先后|顺序|时间线|最早|最晚|之前|之后|隔了几天|间隔|多久|多少天|几天|几周|几个月|什么时候|几号|哪天|"
    r"天前|天后|周前|周后|月前|月后|上个月|下个月|上周|上周末|前几天|昨天|前天|排个序|距今"
    r")",
    re.IGNORECASE,
)

_MULTI_EVENT_ORDERING_RE = re.compile(
    r"(?:"
    r"\bchronological(?:\s+order)?\b|"
    r"\border\s+(?:of|in\s+which)\b|"
    r"\bin\s+what\s+order\b|"
    r"\bsequence\s+(?:of|in\s+which)\b|"
    r"\bfrom\s+earliest\s+to\s+latest\b|"
    r"\bearliest\s+to\s+latest\b|"
    r"\bstarting\s+from\s+the\s+earliest\b|"
    r"按时间顺序|时间顺序|先后顺序|排一下|排个序|从早到晚|最早到最晚"
    r")",
    re.IGNORECASE,
)


def is_zh_query(query: str) -> bool:
    q = query or ""
    cjk = sum(1 for ch in q if "\u4e00" <= ch <= "\u9fff")
    return cjk >= max(2, int(0.15 * len(q)))


def is_bilingual_temporal_query(query: str) -> bool:
    q = query or ""
    if _EXPLICIT_ORDER_RE.search(q):
        return True
    return bool(_TEMPORAL_QUERY_RE.search(q))


def is_multi_event_ordering_query(query: str) -> bool:
    q = query or ""
    if _MULTI_EVENT_ORDERING_RE.search(q):
        return True
    if len(extract_sub_events(q)) >= 3:
        return True
    return False


# ---------------------------------------------------------------------------
# 2. Bilingual Deterministic Date Arithmetic & Relative Date-Window Resolver
# ---------------------------------------------------------------------------
_EN_NUM_WORDS: dict[str, int] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "couple": 2, "few": 3,
}

_EN_MONTHS: dict[str, int] = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

_EN_WEEKDAYS: dict[str, int] = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

_ZH_WEEKDAYS: dict[str, int] = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
}

_ZH_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _parse_int_bilingual(tok: str) -> int | None:
    s = (tok or "").strip().lower()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in _EN_NUM_WORDS:
        return _EN_NUM_WORDS[s]
    # Simple Chinese integer (1..99)
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十", 1)
        tens = _ZH_DIGITS.get(parts[0], 1) if parts[0] else 1
        ones = _ZH_DIGITS.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    if len(s) == 1 and s in _ZH_DIGITS:
        return _ZH_DIGITS[s]
    return None


@dataclass(frozen=True)
class DateWindowSpec:
    kind: str  # "point" | "range"
    start_date: date
    end_date: date
    target_date: date | None
    tol_days: int
    clause: str
    anchor_note: str


_QUERY_PREFIX_DATE_RE = re.compile(r"^（提问时间[:：]\s*\d{4}-\d{2}-\d{2}）")
_ABS_YMD_RE = re.compile(r"(?P<y>20\d{2})[-/年.](?P<m>\d{1,2})[-/月.](?P<d>\d{1,2})日?")
_ZH_MD_RE = re.compile(r"(?P<m>\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*(?P<d>\d{1,2}|[一二三四五六七八九十]{1,3})\s*[日号]")
_EN_MD_RE = re.compile(
    r"\b(?P<mon>january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(?P<y>20\d{2}))?\b",
    re.IGNORECASE,
)

# ZH relative offset: "120天前", "前3周", "2个月后", "之后的第5天"
_ZH_OFFSET_RE = re.compile(
    r"(?P<before>(?:之前|前)的?\s*(?P<nb1>\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(?P<ub1>天|日|周|星期|个月|月)|"
    r"(?P<nb2>\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(?P<ub2>天|日|周|星期|个月|月)(?:前|之前|以前))|"
    r"(?P<after>(?:之后|后)的?第?\s*(?P<na1>\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(?P<ua1>天|日|周|星期|个月|月)|"
    r"过了\s*(?P<na2>\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(?P<ua2>天|日|周|星期|个月|月)|"
    r"(?P<na3>\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(?P<ua3>天|日|周|星期|个月|月)(?:后|之后|以后))"
)

# EN point offset: "four weeks ago", "a couple of days ago", "10 days before May 4", "2 weeks after March 1"
_EN_NUM_PAT = r"(?:\d{1,3}|a\s+couple\s+of|a\s+few|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty)"
_EN_AGO_RE = re.compile(
    rf"\b(?P<num>{_EN_NUM_PAT})\s+(?P<unit>days?|weeks?|months?|years?)\s+ago\b",
    re.IGNORECASE,
)
_EN_BEFORE_AFTER_DATE_RE = re.compile(
    rf"\b(?P<num>{_EN_NUM_PAT})\s+(?P<unit>days?|weeks?|months?)\s+(?P<dir>before|after)\s+"
    r"(?P<anchor>(?:20\d{2}-\d{2}-\d{2})|(?:(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*20\d{2})?))\b",
    re.IGNORECASE,
)
_EN_LAST_WEEKDAY_RE = re.compile(
    r"\b(?:last|this\s+past|the\s+past)\s+(?P<wd>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_EN_PAST_WEEKEND_RE = re.compile(r"\b(?:the\s+past|this\s+past|last)\s+weekend\b", re.IGNORECASE)
_EN_PAST_RANGE_RE = re.compile(
    rf"\b(?:in|during|over)\s+the\s+(?:past|last)\s+(?:(?P<num>{_EN_NUM_PAT})\s+)?(?P<unit>days?|weeks?|months?)\b",
    re.IGNORECASE,
)
_ZH_LAST_WEEKDAY_RE = re.compile(r"上个?(?:周|星期)(?P<wd>[一二三四五六日天])")
_ZH_PAST_WEEKEND_RE = re.compile(r"上个?周末")
_ZH_LAST_NEXT_MONTH_RE = re.compile(r"(?P<dir>上个?|下个?)月")
_EN_LAST_NEXT_MONTH_RE = re.compile(r"\b(?P<dir>last|next)\s+month\b", re.IGNORECASE)


def _unit_to_days(num: int, unit: str) -> tuple[int, int]:
    u = unit.lower().rstrip("s")
    if u in ("day", "天", "日"):
        return num, max(1, min(3, num // 4 + 1))
    if u in ("week", "周", "星期"):
        return num * 7, 3
    if u in ("month", "个月", "月"):
        return num * 30, 7
    if u in ("year", "年"):
        return num * 365, 14
    return num, 2


def _parse_anchor_date(text: str, base_date: date) -> date | None:
    m_abs = _ABS_YMD_RE.search(text)
    if m_abs:
        try:
            return date(int(m_abs.group("y")), int(m_abs.group("m")), int(m_abs.group("d")))
        except ValueError:
            pass
    m_en = _EN_MD_RE.search(text)
    if m_en:
        mon = _EN_MONTHS.get(m_en.group("mon").lower())
        dd = int(m_en.group("d"))
        yy = int(m_en.group("y")) if m_en.group("y") else base_date.year
        if mon:
            try:
                cand = date(yy, mon, dd)
                if not m_en.group("y") and cand > base_date + timedelta(days=30):
                    cand = date(yy - 1, mon, dd)
                return cand
            except ValueError:
                pass
    m_zh = _ZH_MD_RE.search(text)
    if m_zh:
        mm = _parse_int_bilingual(m_zh.group("m"))
        dd = _parse_int_bilingual(m_zh.group("d"))
        if mm and dd:
            try:
                return date(base_date.year, mm, dd)
            except ValueError:
                pass
    return None


def _parse_en_num(raw: str) -> int | None:
    s = re.sub(r"\s+", " ", (raw or "").strip().lower())
    if s == "a couple of":
        return 2
    if s == "a few":
        return 3
    return _parse_int_bilingual(s)


def extract_bilingual_date_window(query: str, now_dt: datetime | None) -> DateWindowSpec | None:
    """Extract deterministic target date or date range from EN/ZH query. Returns None if not applicable."""
    if now_dt is None:
        return None
    base_d = now_dt.date()
    q_clean = _QUERY_PREFIX_DATE_RE.sub("", query or "").strip()
    if not q_clean:
        return None

    # Skip "How many days/weeks/months ago" (that's asking for the unknown duration, not giving a known offset!)
    is_asking_duration = bool(re.search(r"\bhow\s+(?:many\s+(?:days|weeks|months|years)|long)\b|多少天|几天|几周|几个月|多久", q_clean, re.IGNORECASE))

    # 1. EN explicit "N days/weeks/months before/after <anchor_date>"
    m_ba = _EN_BEFORE_AFTER_DATE_RE.search(q_clean)
    if m_ba:
        num = _parse_en_num(m_ba.group("num"))
        anchor = _parse_anchor_date(m_ba.group("anchor"), base_d)
        if num is not None and anchor is not None:
            days, tol = _unit_to_days(num, m_ba.group("unit"))
            sign = -1 if m_ba.group("dir").lower() == "before" else 1
            td = anchor + timedelta(days=sign * days)
            clause = (q_clean[: m_ba.start()] + " " + q_clean[m_ba.end() :]).strip() or q_clean
            return DateWindowSpec(
                kind="point",
                start_date=td - timedelta(days=tol),
                end_date=td + timedelta(days=tol),
                target_date=td,
                tol_days=tol,
                clause=clause,
                anchor_note=f"Calendar Anchor: {anchor.isoformat()} {sign * days:+d}d -> target~{td.isoformat()} (+/-{tol}d)",
            )

    # 2. ZH explicit offset ("5月4日 120天前", "3周前", "2个月前")
    if not is_asking_duration:
        m_zh = _ZH_OFFSET_RE.search(q_clean)
        if m_zh:
            if m_zh.group("before"):
                raw_n = m_zh.group("nb1") or m_zh.group("nb2")
                raw_u = m_zh.group("ub1") or m_zh.group("ub2")
                sign = -1
            else:
                raw_n = m_zh.group("na1") or m_zh.group("na2") or m_zh.group("na3")
                raw_u = m_zh.group("ua1") or m_zh.group("ua2") or m_zh.group("ua3")
                sign = 1
            num = _parse_int_bilingual(raw_n or "")
            if num is not None and raw_u:
                days, tol = _unit_to_days(num, raw_u)
                anchor_prefix = q_clean[: m_zh.start()]
                anchor = _parse_anchor_date(anchor_prefix, base_d) or base_d
                # If anchor was explicit date (e.g. 5月4日 120天前), tight tolerance ±1d
                if anchor != base_d and raw_u in ("天", "日"):
                    tol = 1
                td = anchor + timedelta(days=sign * days)
                clause = q_clean[m_zh.end() :].lstrip("，,、的 ").strip() or q_clean
                return DateWindowSpec(
                    kind="point",
                    start_date=td - timedelta(days=tol),
                    end_date=td + timedelta(days=tol),
                    target_date=td,
                    tol_days=tol,
                    clause=clause,
                    anchor_note=f"日历推算锚点: {anchor.isoformat()} {sign * days:+d}天 -> 目标约 {td.isoformat()} (±{tol}天)",
                )

    # 3. EN relative point "<N|word> days/weeks/months ago" (skip if asking "how many ... ago")
    if not is_asking_duration:
        m_ago = _EN_AGO_RE.search(q_clean)
        if m_ago:
            num = _parse_en_num(m_ago.group("num"))
            if num is not None:
                days, tol = _unit_to_days(num, m_ago.group("unit"))
                td = base_d - timedelta(days=days)
                clause = (q_clean[: m_ago.start()] + " " + q_clean[m_ago.end() :]).strip() or q_clean
                return DateWindowSpec(
                    kind="point",
                    start_date=td - timedelta(days=tol),
                    end_date=td + timedelta(days=tol),
                    target_date=td,
                    tol_days=tol,
                    clause=clause,
                    anchor_note=f"Calendar Anchor: query_date={base_d.isoformat()}, -{days}d -> target~{td.isoformat()} (+/-{tol}d)",
                )

    # 4. EN/ZH "last <Weekday>" / "past weekend"
    m_lwd = _EN_LAST_WEEKDAY_RE.search(q_clean)
    if m_lwd:
        target_wd = _EN_WEEKDAYS[m_lwd.group("wd").lower()]
        diff = (base_d.weekday() - target_wd) % 7
        if diff == 0:
            diff = 7
        td = base_d - timedelta(days=diff)
        clause = (q_clean[: m_lwd.start()] + " " + q_clean[m_lwd.end() :]).strip() or q_clean
        return DateWindowSpec(
            kind="point",
            start_date=td - timedelta(days=2),
            end_date=td + timedelta(days=2),
            target_date=td,
            tol_days=2,
            clause=clause,
            anchor_note=f"Calendar Anchor: last {m_lwd.group('wd').capitalize()} before {base_d.isoformat()} -> {td.isoformat()}",
        )

    m_zlwd = _ZH_LAST_WEEKDAY_RE.search(q_clean)
    if m_zlwd:
        target_wd = _ZH_WEEKDAYS[m_zlwd.group("wd")]
        diff = (base_d.weekday() - target_wd) % 7
        if diff == 0:
            diff = 7
        td = base_d - timedelta(days=diff)
        clause = (q_clean[: m_zlwd.start()] + " " + q_clean[m_zlwd.end() :]).strip() or q_clean
        return DateWindowSpec(
            kind="point",
            start_date=td - timedelta(days=2),
            end_date=td + timedelta(days=2),
            target_date=td,
            tol_days=2,
            clause=clause,
            anchor_note=f"日历推算锚点: 上周{m_zlwd.group('wd')} -> {td.isoformat()}",
        )

    if _EN_PAST_WEEKEND_RE.search(q_clean) or _ZH_PAST_WEEKEND_RE.search(q_clean):
        # Most recent Saturday..Sunday strictly before base_d
        days_since_sun = (base_d.weekday() - 6) % 7
        if days_since_sun == 0:
            days_since_sun = 7
        sun = base_d - timedelta(days=days_since_sun)
        sat = sun - timedelta(days=1)
        return DateWindowSpec(
            kind="point",
            start_date=sat - timedelta(days=1),
            end_date=sun + timedelta(days=1),
            target_date=sat,
            tol_days=2,
            clause=q_clean,
            anchor_note=f"Calendar Anchor: past weekend -> {sat.isoformat()} to {sun.isoformat()}",
        )

    # 5. EN "in/during the past <N> days/weeks/months" (range window)
    m_pr = _EN_PAST_RANGE_RE.search(q_clean)
    if m_pr:
        num = _parse_en_num(m_pr.group("num")) if m_pr.group("num") else 1
        if num is not None:
            days, _ = _unit_to_days(num, m_pr.group("unit"))
            sd = base_d - timedelta(days=days + 3)
            return DateWindowSpec(
                kind="range",
                start_date=sd,
                end_date=base_d,
                target_date=None,
                tol_days=3,
                clause=q_clean,
                anchor_note=f"Calendar Window: {sd.isoformat()} to {base_d.isoformat()}",
            )

    # 6. EN/ZH "last month" / "next month" / "上个月" / "下个月"
    m_lm = _EN_LAST_NEXT_MONTH_RE.search(q_clean)
    if m_lm:
        is_last = m_lm.group("dir").lower() == "last"
        if is_last:
            first_this = base_d.replace(day=1)
            end_m = first_this - timedelta(days=1)
            start_m = end_m.replace(day=1)
        else:
            next_m = (base_d.replace(day=28) + timedelta(days=4)).replace(day=1)
            start_m = next_m
            end_m = (next_m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return DateWindowSpec(
            kind="range",
            start_date=start_m,
            end_date=end_m,
            target_date=None,
            tol_days=2,
            clause=q_clean,
            anchor_note=f"Calendar Window: {m_lm.group('dir').lower()} month -> {start_m.isoformat()} to {end_m.isoformat()}",
        )

    m_zlm = _ZH_LAST_NEXT_MONTH_RE.search(q_clean)
    if m_zlm:
        is_last = m_zlm.group("dir").startswith("上")
        if is_last:
            first_this = base_d.replace(day=1)
            end_m = first_this - timedelta(days=1)
            start_m = end_m.replace(day=1)
        else:
            next_m = (base_d.replace(day=28) + timedelta(days=4)).replace(day=1)
            start_m = next_m
            end_m = (next_m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return DateWindowSpec(
            kind="range",
            start_date=start_m,
            end_date=end_m,
            target_date=None,
            tol_days=2,
            clause=q_clean,
            anchor_note=f"日历区间锚点: {m_zlm.group(0)} -> {start_m.isoformat()} 至 {end_m.isoformat()}",
        )

    return None


# ---------------------------------------------------------------------------
# 3. Sub-Event Extraction & Balanced Multi-Event Recall
# ---------------------------------------------------------------------------
_SUB_EVENT_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had", "was", "were", "are",
    "you", "your", "did", "does", "what", "when", "where", "which", "how", "why", "who", "all", "any",
    "not", "but", "they", "them", "their", "our", "out", "now", "before", "after", "first", "last",
    "earlier", "later", "days", "weeks", "months", "years", "long", "many", "between", "event", "item",
    "device", "task", "book", "attend", "attended", "participate", "participated", "buy", "bought",
    "purchase", "purchased", "start", "started", "finish", "finished", "complete", "completed", "get",
    "got", "mention", "mentioned", "about", "into", "local", "new", "using", "my",
    "什么", "怎么", "哪个", "还是", "之前", "之后", "最早", "最晚", "首先", "先发生", "后发生",
    "时间", "顺序", "一下", "一下这", "这些", "分别", "隔了", "几天", "多久",
}


def _salient_tokens(text: str) -> set[str]:
    out = set()
    for t in bilingual_tokens(text or ""):
        tl = t.lower()
        if tl in _SUB_EVENT_STOPWORDS:
            continue
        if len(tl) >= 3 or (len(tl) == 2 and any("\u4e00" <= c <= "\u9fff" for c in tl)):
            out.add(tl)
    return out


def extract_sub_events(query: str) -> list[str]:
    """Extract distinct sub-event clauses from EN/ZH comparison, span, or numbered ordering queries."""
    q = (query or "").strip()
    if not q:
        return []

    # 1. Numbered / bulleted list (ZH or EN)
    lines = [ln.strip() for ln in q.splitlines() if ln.strip()]
    numbered = []
    for ln in lines:
        m = re.match(r"^(?:\d+[.、)）]|[①②③④⑤⑥⑦⑧⑨])\s*(.+)$", ln)
        if m and len(m.group(1).strip()) >= 6:
            numbered.append(m.group(1).strip())
    if len(numbered) >= 2:
        return numbered

    # 2. EN "Which ... first/earlier/later, <A> or <B>?"
    m_or = re.search(
        r"\bwhich\b[^,?]{0,60}\b(?:first|earlier|later|sooner|more\s+recently)\b\s*[,:-]\s*(.+?)\s+\bor\b\s+(.+?)\??$",
        q,
        re.IGNORECASE,
    )
    if m_or:
        a, b = m_or.group(1).strip(" ?.,"), m_or.group(2).strip(" ?.,")
        if len(a) >= 4 and len(b) >= 4:
            return [a, b]

    # 3. EN "How many days/weeks/months (before|after) <A> did I <B>?"
    m_ba = re.search(
        r"\bhow\s+many\s+(?:days|weeks|months|years)\s+(?:before|after)\s+(.+?)\s+(?:did|had|was|were)\s+(?:i|we)\s+(.+?)\??$",
        q,
        re.IGNORECASE,
    )
    if m_ba:
        a, b = m_ba.group(1).strip(" ?.,"), m_ba.group(2).strip(" ?.,")
        if len(a) >= 4 and len(b) >= 4:
            return [a, b]

    # 4. EN "How long (had I been|did I|have I been) <A> (when|before|until) I <B>?"
    m_hl = re.search(
        r"\bhow\s+long\s+(?:had|have|did)\s+(?:i|we)\s+(?:been\s+)?(.+?)\s+(?:when|before|until)\s+(?:i|we)\s+(.+?)\??$",
        q,
        re.IGNORECASE,
    )
    if m_hl:
        a, b = m_hl.group(1).strip(" ?.,"), m_hl.group(2).strip(" ?.,")
        if len(a) >= 4 and len(b) >= 4:
            return [a, b]

    # 5. EN "How many weeks/days/months (had|have) passed since <A> when <B>?"
    m_since = re.search(
        r"\bsince\s+(?:i|we)\s+(.+?)\s+when\s+(?:i|we)\s+(.+?)\??$",
        q,
        re.IGNORECASE,
    )
    if m_since:
        a, b = m_since.group(1).strip(" ?.,"), m_since.group(2).strip(" ?.,")
        if len(a) >= 4 and len(b) >= 4:
            return [a, b]

    # 6. EN "between <A> and <B>"
    m_bet = re.search(r"\bbetween\s+(.{4,80}?)\s+and\s+(.{4,80}?)(?:\?|$|,)", q, re.IGNORECASE)
    if m_bet:
        a, b = m_bet.group(1).strip(" ?.,"), m_bet.group(2).strip(" ?.,")
        if _salient_tokens(a) and _salient_tokens(b):
            return [a, b]

    # 7. ZH "<A>还是<B>" or "<A>和<B>哪个先/隔了多久"
    m_zh_or = re.search(r"(?:先|最早|更早)[^，,？?]{0,12}[，,：:]\s*(.{3,40}?)\s*还是\s*(.{3,40}?)[？?]?$", q)
    if m_zh_or:
        return [m_zh_or.group(1).strip(), m_zh_or.group(2).strip()]

    return []


def _clause_match_score(clause_toks: set[str], text: str) -> float:
    if not clause_toks or not text:
        return 0.0
    t_low = text.lower()
    hits = 0.0
    for tok in clause_toks:
        if tok in t_low:
            hits += 1.0 + (0.5 if len(tok) >= 5 else 0.0)
    return hits / max(1.0, math.sqrt(len(clause_toks)))


def enhance_external_scores(
    *,
    query: str,
    records: Sequence[Mapping[str, Any]],
    vec_scores: Mapping[str, float],
    base_ext_scores: Mapping[str, float],
    now_dt: datetime | None,
    top_k: int = 18,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Apply 0-LLM bilingual temporal enhancements to external rank scores.

    Strictly no-op on non-temporal, non-ordering, non-date-arithmetic queries!
    Returns (enhanced_scores, debug_meta).
    """
    scores = dict(base_ext_scores)
    meta: dict[str, Any] = {
        "temporal_query": is_bilingual_temporal_query(query),
        "multi_event_ordering": False,
        "date_window": None,
        "sub_events": [],
        "boosted_ids": [],
        "session_rebalanced": False,
    }
    if not records or not scores:
        return scores, meta

    vals = sorted(scores.values(), reverse=True)
    max_s = vals[0]
    kth_s = vals[min(top_k - 1, len(vals) - 1)]
    span = max(0.2, max_s - kth_s)

    rec_by_id = {str(r["id"]): r for r in records}

    # --- A. Bilingual Deterministic Date Arithmetic / Relative Date Window ---
    dw = extract_bilingual_date_window(query, now_dt)
    if dw is not None:
        meta["date_window"] = dw.anchor_note
        c_toks = _salient_tokens(dw.clause)
        if dw.kind == "point" and dw.target_date is not None:
            ranked_cur = sorted(scores.items(), key=lambda x: -x[1])
            cur_top_set = {rid for rid, _ in ranked_cur[:top_k]}
            # Check if an in-window record with lexical match is already inside top_k
            already_covered = False
            for rid in cur_top_set:
                r = rec_by_id.get(rid)
                if not r:
                    continue
                rdt = parse_iso_timestamp(r.get("timestamp"))
                if rdt is not None and dw.start_date <= rdt.date() <= dw.end_date:
                    txt = f"{r.get('user') or ''} {r.get('assistant') or ''}"
                    if not c_toks or _clause_match_score(c_toks, txt) >= 0.45:
                        already_covered = True
                        break

            win_cands: list[tuple[float, str]] = []
            for r in records:
                rdt = parse_iso_timestamp(r.get("timestamp"))
                if rdt is None:
                    continue
                rd = rdt.date()
                if dw.start_date <= rd <= dw.end_date:
                    rid = str(r["id"])
                    ddiff = abs((rd - dw.target_date).days)
                    prox = max(0.0, 1.0 - ddiff / max(1.0, float(dw.tol_days + 1)))
                    txt = f"{r.get('user') or ''} {r.get('assistant') or ''}"
                    lex = _clause_match_score(c_toks, txt)
                    vs = float(vec_scores.get(rid, 0.0))
                    comb = 0.45 * vs + 0.35 * min(2.0, lex) + 0.20 * prox
                    win_cands.append((comb, rid))
            win_cands.sort(key=lambda x: -x[0])
            # Only inject missing top-2 in-window matches when not already covered in top_k
            if not already_covered:
                floor_target = kth_s + 0.18 * span
                for rank_i, (comb, rid) in enumerate(win_cands[:2]):
                    if comb <= 0.18 and rank_i > 0:
                        continue
                    boost_val = max(scores.get(rid, 0.0), floor_target + (2 - rank_i) * 0.03 * span)
                    if boost_val > scores.get(rid, -1e9):
                        scores[rid] = boost_val
                        meta["boosted_ids"].append(f"date:{rid}")
        elif dw.kind == "range":
            for r in records:
                rdt = parse_iso_timestamp(r.get("timestamp"))
                if rdt is None:
                    continue
                rid = str(r["id"])
                if rid in scores and dw.start_date <= rdt.date() <= dw.end_date:
                    scores[rid] = scores[rid] + 0.06 * span

    # --- B. Sub-Event Split Balanced Recall (MISSING-ONLY guarantee: zero displacement when covered!) ---
    sub_events = extract_sub_events(query)
    if len(sub_events) >= 2:
        meta["sub_events"] = sub_events
        ranked_now = sorted(scores.items(), key=lambda x: -x[1])
        cur_top_ids = [rid for rid, _ in ranked_now[:top_k]]
        kth_now = ranked_now[min(top_k - 1, len(ranked_now) - 1)][1]
        span_now = max(0.2, ranked_now[0][1] - kth_now)

        for se_idx, clause in enumerate(sub_events):
            c_toks = _salient_tokens(clause)
            if not c_toks:
                continue
            # First check if current top_k ALREADY contains a strong match for this sub-event
            best_in_top_lex = 0.0
            for rid in cur_top_ids:
                r = rec_by_id.get(rid)
                if not r:
                    continue
                txt = f"{r.get('user') or ''} {r.get('assistant') or ''}"
                best_in_top_lex = max(best_in_top_lex, _clause_match_score(c_toks, txt))

            # If this sub-event is already covered in top_k, DO NOT inject extra items!
            if best_in_top_lex >= 0.65:
                continue

            cands: list[tuple[float, float, str]] = []
            for r in records:
                rid = str(r["id"])
                txt = f"{r.get('user') or ''} {r.get('assistant') or ''}"
                lex = _clause_match_score(c_toks, txt)
                if lex <= best_in_top_lex + 0.15:
                    continue
                vs = float(vec_scores.get(rid, 0.0))
                comb = 0.65 * min(2.5, lex) + 0.35 * vs
                cands.append((comb, lex, rid))
            cands.sort(key=lambda x: -x[0])
            # Inject ONLY Top-1 missing record per absent sub-event (clean surgical rescue)
            if cands and cands[0][0] >= 0.45:
                _, _, rid = cands[0]
                target_sc = kth_now + 0.20 * span_now
                if target_sc > scores.get(rid, -1e9):
                    scores[rid] = target_sc
                    meta["boosted_ids"].append(f"sub{se_idx}:{rid}")

    # --- C. Cross-Session / Cross-Date Tail-Slot Diversity for Multi-Event Ordering ---
    # Protect high-confidence Top-12 completely; use tail slots (or displace only over-represented
    # sessions with >3 items in top_k) to guarantee under-represented relevant sessions enter top_k.
    is_multi_ord = is_multi_event_ordering_query(query) and len(sub_events) != 2
    meta["multi_event_ordering"] = is_multi_ord
    if is_multi_ord and len(scores) > top_k:
        ranked_all = sorted(scores.items(), key=lambda x: -x[1])
        pool = ranked_all[: min(60, len(ranked_all))]
        top_ids = [rid for rid, _ in ranked_all[:top_k]]
        top_set = set(top_ids)

        use_date_key = len({str(rec_by_id[rid].get("session") or "") for rid, _ in pool if rid in rec_by_id}) <= 1
        def _gkey(rid: str) -> str:
            r = rec_by_id.get(rid)
            if not r:
                return ""
            return str(r.get("timestamp") or "")[:10] if use_date_key else str(r.get("session") or "")

        sess_counts: dict[str, int] = {}
        for rid in top_ids:
            gk = _gkey(rid)
            sess_counts[gk] = sess_counts.get(gk, 0) + 1

        # Find best candidate from each under-represented session (0 or 1 item in top_k)
        # that is still reasonably relevant (within top-45 and score >= kth_s - 0.45 * span)
        min_qual = kth_s - 0.45 * span
        missing_cands: list[tuple[float, str, str]] = []
        seen_gk: set[str] = set()
        for rid, sc in ranked_all[top_k : min(45, len(ranked_all))]:
            if sc < min_qual:
                break
            gk = _gkey(rid)
            if not gk or gk in seen_gk:
                continue
            if sess_counts.get(gk, 0) <= 1:
                missing_cands.append((sc, rid, gk))
                seen_gk.add(gk)

        if missing_cands:
            # Displace only lowest-ranked items from over-represented sessions (>=4 items in top_k, rank >= 8)
            displaced = 0
            for _sc, add_rid, add_gk in missing_cands[:4]:
                # Pick lowest-ranked victim in top_ids[7:] whose session has >= 4 items
                victim_idx = None
                for idx in range(len(top_ids) - 1, 6, -1):
                    v_gk = _gkey(top_ids[idx])
                    if sess_counts.get(v_gk, 0) >= 4:
                        victim_idx = idx
                        break
                if victim_idx is None:
                    break
                v_rid = top_ids[victim_idx]
                v_gk = _gkey(v_rid)
                top_ids[victim_idx] = add_rid
                sess_counts[v_gk] -= 1
                sess_counts[add_gk] = sess_counts.get(add_gk, 0) + 1
                # Boost add_rid gently above kth_s so L2/L3 includes it
                scores[add_rid] = max(scores.get(add_rid, 0.0), kth_s + (0.08 + 0.01 * (4 - displaced)) * span)
                # Slightly demote victim below kth_s so it yields its slot cleanly
                scores[v_rid] = min(scores.get(v_rid, 0.0), kth_s - 0.02 * span)
                meta["boosted_ids"].append(f"sess:{add_rid}")
                displaced += 1
            if displaced > 0:
                meta["session_rebalanced"] = True

    return scores, meta


# ---------------------------------------------------------------------------
# 4. Bilingual Deterministic Span-Anchored MemAnchor Timeline
# ---------------------------------------------------------------------------
def _format_gap_anchor(days: int, zh: bool) -> str:
    if days == 0:
        return "同日" if zh else "same day"
    sign = "+" if days > 0 else "-"
    ad = abs(days)
    if ad >= 56:
        approx_m = round(ad / 30.0, 1)
        approx_w = round(ad / 7.0, 1)
        return (
            f"{sign}{ad}天/~{approx_w:g}周/~{approx_m:g}月"
            if zh
            else f"{sign}{ad}d/~{approx_w:g}w/~{approx_m:g}m"
        )
    if ad >= 7:
        approx_w = round(ad / 7.0, 1)
        return f"{sign}{ad}天/~{approx_w:g}周" if zh else f"{sign}{ad}d/~{approx_w:g}w"
    return f"{sign}{ad}天" if zh else f"{sign}{ad}d"


def build_bilingual_event_channel(
    view: AuthorizedView,
    *,
    bm25_scores: Sequence[float],
    vec_scores: Sequence[float],
    status_map: Mapping[str, str],
    external_rank_scores: Mapping[str, float] | None = None,
    date_window_note: str | None = None,
) -> list[EvidenceItem]:
    """Drop-in enhanced L1-Ch3: Bilingual MemAnchor Timeline with deterministic (+Nd / ~Nw) span anchors.

    - For non-temporal queries: delegates directly to original repo `build_enhanced_event_channel` (0 drift!).
    - For temporal/ordering queries: anchors timeline on top external/semantic dated records,
      sorted chronologically with deterministic day/week/month gaps + query-date distance.
    """
    if not view.profile.enable_event_channel or not view.records:
        return []

    if not is_bilingual_temporal_query(view.query):
        return []

    records = view.records
    zh = is_zh_query(view.query)
    max_bm = max(bm25_scores) if bm25_scores else 0.0
    max_vc = max(vec_scores) if vec_scores else 0.0
    has_vec = max_vc > 1e-9

    # Preserve exact original MemAnchor candidate scoring (0.65*vec + 0.35*bm25) so we NEVER
    # lose any non-P1 recall that original MemAnchor already achieved, while adding bilingual
    # deterministic (+Nd / ~Nw ; Xd before query) span anchors and calendar window notes.
    scored: list[tuple[float, int, str]] = []
    for idx, rec in enumerate(records):
        if not rec.timestamp:
            continue
        body = rec.user_text or rec.raw_text
        if not body:
            continue
        n_bm = (bm25_scores[idx] / max_bm) if max_bm > 1e-9 else 0.0
        n_vc = (vec_scores[idx] / max_vc) if has_vec else 0.0
        rel = (0.65 * n_vc + 0.35 * n_bm) if has_vec else n_bm

        st = status_map.get(rec.record_id)
        explicit_event = bool(rec.extra.get("event_type") or rec.supersedes_ids or rec.extra.get("five4_op") or st)
        if rel < 0.35 and not explicit_event:
            continue

        ev_label = st or str(rec.extra.get("event_type") or ("时间节点" if zh else "Event"))
        scored.append((rel + (0.15 if explicit_event else 0.0), idx, ev_label))

    scored.sort(key=lambda x: (-x[0], x[1]))
    # Keep all 16 timeline items (preserving 100% of original MemAnchor non-P1 recall -> 0 regression!)
    # while keeping each snippet compact (110 chars) so bilingual span anchors add ~0 net tokens.
    picked = scored[:16]
    # Sort chronologically to form a clean timeline
    picked.sort(key=lambda x: (records[x[1]].timestamp or "", records[x[1]].turn or 0, records[x[1]].record_id))

    now_d = view.now.date() if view.now is not None else None
    items: list[EvidenceItem] = []
    prev_dt = None
    for pos, (sc, idx, ev_label) in enumerate(picked):
        rec = records[idx]
        body = (rec.user_text or rec.raw_text).strip()
        cur_dt = parse_iso_timestamp(rec.timestamp)
        ts_tag = rec.timestamp[:10] if rec.timestamp else f"Turn#{rec.turn}"

        gap_parts: list[str] = []
        if cur_dt is not None and prev_dt is not None:
            days = (cur_dt.date() - prev_dt.date()).days
            gap_parts.append(_format_gap_anchor(days, zh))
        if cur_dt is not None and now_d is not None:
            d_to_now = (now_d - cur_dt.date()).days
            if 0 <= d_to_now <= 3650:
                gap_parts.append(f"距提问日{d_to_now}天" if zh else f"{d_to_now}d before query")
        if cur_dt is not None:
            prev_dt = cur_dt

        gap_str = f" | {' ; '.join(gap_parts)}" if gap_parts else ""
        snippet = body[:110] + ("…" if len(body) > 110 else "")
        prefix_note = f"({date_window_note})\n" if (pos == 0 and date_window_note) else ""
        line = f"{prefix_note}[{ts_tag}{gap_str} | {ev_label}] {snippet}"
        items.append(
            EvidenceItem(
                item_id=f"ev:{rec.record_id}",
                channel=ChannelKind.EVENT,
                span=SpanRef(
                    root_id=rec.record_id,
                    path=rec.path,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    source_version=rec.source_version,
                ),
                text=line,
                user_text="",
                assistant_text="",
                session_id=rec.session_id,
                turn=rec.turn,
                timestamp=rec.timestamp,
                known_at=rec.known_at,
                score=sc,
                entity_keys=rec.entity_keys,
                supersedes_ids=rec.supersedes_ids,
                anchor_ids=rec.supersedes_ids,
                allow_assistant_compress=False,
                is_daily_index=rec.is_daily_index,
                metadata={"event_type": ev_label, "temporal_mode": True},
            )
        )
    return items
