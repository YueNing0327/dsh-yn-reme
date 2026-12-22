#!/usr/bin/env python3
"""Internal temporal anchor and cue extraction helpers for NextGen V12 Multi-Path Recall."""

from __future__ import annotations

from datetime import date, timedelta
import re
from typing import Any

from ._recall_utils import _MAX_ORDINAL, _safe_str


def _date_to_ordinal(d: date | None) -> int | None:
    return d.toordinal() if d is not None else None


def _clamp_ord(val: int) -> int:
    if val < 1:
        return 1
    if val > _MAX_ORDINAL:
        return _MAX_ORDINAL
    return val


MONTH_MAP: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
    "一月": 1,
    "二月": 2,
    "三月": 3,
    "四月": 4,
    "五月": 5,
    "六月": 6,
    "七月": 7,
    "八月": 8,
    "九月": 9,
    "十月": 10,
    "十一月": 11,
    "十二月": 12,
}

WEEKDAY_MAP: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
    "周一": 0,
    "星期一": 0,
    "周二": 1,
    "星期二": 1,
    "周三": 2,
    "星期三": 2,
    "周四": 3,
    "星期四": 3,
    "周五": 4,
    "星期五": 4,
    "周六": 5,
    "星期六": 5,
    "周日": 6,
    "星期日": 6,
    "星期天": 6,
}

_ISO_DATE_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])(?!\d)", re.ASCII)
_ISO_DATE_LIKE_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", re.ASCII)
_ZH_DATE_RE = re.compile(
    r"(?:(?<!\d)(19\d{2}|20\d{2})\s*年\s*)?(?<!\d)(1[0-2]|0?[1-9])\s*月(?:\s*(?<!\d)([12]\d|3[01]|0?[1-9])\s*[日号])?",
    re.ASCII,
)
_EN_MONTH_DAY_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+"
    r"([12]\d|3[01]|0?[1-9])(?:st|nd|rd|th)?(?:,?\s+(19\d{2}|20\d{2}))?\b",
    re.IGNORECASE | re.ASCII,
)
_EN_DAY_MONTH_RE = re.compile(
    r"\b([12]\d|3[01]|0?[1-9])(?:st|nd|rd|th)?\s+(?:of\s+)?"
    r"(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?(?:,?\s+(19\d{2}|20\d{2}))?\b",
    re.IGNORECASE | re.ASCII,
)
_EN_MONTH_YEAR_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+(19\d{2}|20\d{2})\b",
    re.IGNORECASE | re.ASCII,
)
# Exclude bare "may" (modal verb) and "march" (verb/noun) from unqualified month regex;
# match them only in temporal preposition context below (A09). Also use (?<![a-zA-Z0-9_]) so
# CJK-adjacent English like "苹果in May" matches properly.
_EN_MONTH_ONLY_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(january|february|april|june|july|august|september|october|november|december)(?![a-zA-Z0-9_])",
    re.IGNORECASE | re.ASCII,
)
_EN_MAY_CONTEXT_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(?:in|on|by|from|since|until|before|after|during|of|"
    r"last|next|this|every|month\s+of)\s+may(?![a-zA-Z0-9_])",
    re.IGNORECASE | re.ASCII,
)
_EN_MARCH_CONTEXT_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(?:in|on|by|from|since|until|before|after|during|of|"
    r"last|next|this|every|month\s+of)\s+march(?![a-zA-Z0-9_])",
    re.IGNORECASE | re.ASCII,
)
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", re.ASCII)
_WEEKDAY_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?![a-zA-Z0-9_])|(周[一二三四五六日]|星期[一二三四五六日天])",
    re.IGNORECASE | re.ASCII,
)
# Bound digits to 1..4 chars with strict (?<!\d)/(?!\d) boundaries to prevent suffix truncation & huge-int DoS
_REL_AGO_EN_RE = re.compile(
    r"(?<![a-zA-Z0-9_])((?<!\d)\d{1,4}(?!\d)|a|an|one|two|three|four|five|six|seven|couple|few)"
    r"\s+(day|week|month|year)s?\s+ago\b",
    re.IGNORECASE | re.ASCII,
)
_REL_IN_EN_RE = re.compile(
    r"(?<![a-zA-Z0-9_])in\s+((?<!\d)\d{1,4}(?!\d)|a|an|one|two|three|four|five|six|seven)\s+(day|week|month|year)s?\b",
    re.IGNORECASE | re.ASCII,
)
_REL_SIMPLE_EN_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(yesterday|today|tomorrow|last\s+week|next\s+week|"
    r"last\s+month|next\s+month|last\s+year|next\s+year)(?![a-zA-Z0-9_])",
    re.IGNORECASE | re.ASCII,
)
_REL_ZH_RE = re.compile(
    r"(昨天|今天|明天|前天|后天|上周|下周|上个月|下个月|去年|明年|(?<!\d)(\d{1,4})(?!\d)\s*(天|周|星期|个月|年)前)",
    re.ASCII,
)

_WORD_NUM = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "couple": 2,
    "few": 3,
}

# Tightened bilingual query intent regexes (A09):
# - Excludes "in order to" (purpose clause)
# - Excludes bare modal verb "may" and bare verb "march"
TEMPORAL_QUERY_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(?:when\s+(?:did|was|were|will|is)|chronolog\w*|sequence|"
    r"in\s+order(?!\s+to\b)|order\s+of|order\s+in\s+which|"
    r"timeline|how\s+long|how\s+many\s+(?:days|weeks|months|years)|duration|earliest|latest|prior\s+to|"
    r"subsequent\w*|which\s+(?:came|happened|occurred)\s+(?:first|before|after|earlier|later)|"
    r"what\s+date|which\s+(?:day|month|year|week)|yesterday|last\s+(?:week|month|year)|"
    r"january|february|april|june|july|august|september|october|november|december)(?![a-zA-Z0-9_])|"
    r"(什么时候|何时|先后|顺序|时间线|时间顺序|按时间|最早|最晚|多久|几天|几周|几个月|几年|哪一天|哪个月|哪一年)",
    re.IGNORECASE | re.ASCII,
)

ORDERING_TIMELINE_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(?:chronolog\w*|sequence|in\s+order(?!\s+to\b)|order\s+of|"
    r"order\s+in\s+which|timeline|from\s+earliest|"
    r"progression|evolution|arrange.*(?:order|time)|which\s+(?:came|happened)\s+first|"
    r"series\s+of\s+events|events?.*order|order.*events?)(?![a-zA-Z0-9_])|"
    r"(时间顺序|按时间|先后顺序|排列|时间线|事件顺序|从早到晚|演进|历程)",
    re.IGNORECASE | re.ASCII,
)

BROAD_SUMMARY_RE = re.compile(
    r"(?<![a-zA-Z0-9_])(?:summar\w*|overview|recap|comprehensive|throughout\s+(?:our|the)|across\s+(?:all|our|the)|"
    r"list\s+all|all\s+the\s+(?:events|topics|projects|milestones|things|discussions|updates|changes)|"
    r"key\s+(?:points|themes|events|topics|milestones)|chronolog\w*|timeline|order\s+of|"
    r"evolution|progression|journey)(?![a-zA-Z0-9_])|"
    r"(总结|概括|汇总|综述|整个过程|历程|梳理|列举所有|演变|回顾|全部事件|时间线)",
    re.IGNORECASE | re.ASCII,
)

_CLAUSE_SPLIT_RE = re.compile(
    r"[,，;；.。!！?？\n]+|\b(?:but|however)\b|(?:但是|但|不过)",
    re.IGNORECASE | re.ASCII,
)
_CLAUSE_NEG_RE = re.compile(
    r"(?:不要|不用|无需|不必|别|不是|切勿|不需|别再|不要再|"
    r"(?<![a-zA-Z0-9_])(?:don['’]?t|do\s+not|never|not\s+to|no\s+need\s+to|without|no|avoid|stop)(?![a-zA-Z0-9_]))",
    re.IGNORECASE | re.ASCII,
)


def _has_non_negated_cue(query: Any, pattern: re.Pattern[str]) -> bool:
    """Return True if any clause contains a match of `pattern` not preceded by negation in that clause."""
    q = _safe_str(query).strip()
    if not q:
        return False
    for clause in _CLAUSE_SPLIT_RE.split(q):
        c = clause.strip()
        if not c:
            continue
        for m in pattern.finditer(c):
            prefix = c[: m.start()]
            if _CLAUSE_NEG_RE.search(prefix):
                continue
            return True
    return False


def _has_explicit_negated_cue(query: Any, pattern: re.Pattern[str]) -> bool:
    """Return True if query matches `pattern` ONLY in negated clauses (explicit negation)."""
    q = _safe_str(query).strip()
    if not q or not pattern.search(q):
        return False
    return not _has_non_negated_cue(q, pattern)


def has_broad_summary_cue(query: Any) -> bool:
    """Return True if query contains a non-negated broad/summary cue (clause-level negation, A09)."""
    return _has_non_negated_cue(query, BROAD_SUMMARY_RE)


def has_temporal_cue(query: Any) -> bool:
    """Return True if query contains a non-negated temporal cue (clause-level negation, A09)."""
    return _has_non_negated_cue(query, TEMPORAL_QUERY_RE)


def has_ordering_cue(query: Any) -> bool:
    """Return True if query contains a non-negated ordering/timeline cue (clause-level negation, A09)."""
    return _has_non_negated_cue(query, ORDERING_TIMELINE_RE)


def _month_range_ord(y: int, m: int) -> tuple[int, int]:
    start = date(y, m, 1)
    if m == 12:
        end = date(y, 12, 31)
    else:
        end = date(y, m + 1, 1) - timedelta(days=1)
    return start.toordinal(), end.toordinal()


def _is_span_negated(text: str, pos: int) -> bool:
    """Return True if the clause containing `pos` has a negation cue strictly before `pos` (A09)."""
    clause_start = 0
    for m in _CLAUSE_SPLIT_RE.finditer(text):
        if m.end() <= pos:
            clause_start = m.end()
        elif m.start() >= pos:
            break
    return bool(_CLAUSE_NEG_RE.search(text[clause_start:pos]))


def _span_overlaps(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    for s0, e0 in spans:
        if start < e0 and s0 < end:
            return True
    return False


_SIMPLE_EN_OFFSETS: dict[str, tuple[int, int, int]] = {
    "yesterday": (-1, -1, 7),
    "today": (0, 0, 7),
    "tomorrow": (1, 1, 7),
    "last week": (-10, -4, 14),
    "next week": (4, 10, 14),
    "last month": (-45, -15, 30),
    "next month": (15, 45, 30),
    "last year": (-400, -300, 90),
    "next year": (300, 400, 90),
}
_SIMPLE_ZH_OFFSETS: dict[str, tuple[int, int, int]] = {
    "昨天": (-1, -1, 7),
    "今天": (0, 0, 7),
    "明天": (1, 1, 7),
    "前天": (-2, -2, 7),
    "后天": (2, 2, 7),
    "上周": (-10, -4, 14),
    "下周": (4, 10, 14),
    "上个月": (-45, -15, 30),
    "下个月": (15, 45, 30),
    "去年": (-400, -300, 90),
    "明年": (300, 400, 90),
}


def _extract_relative_intervals(
    s: str,
    ref_ord: int,
    *,
    respect_negation: bool,
) -> list[tuple[int, int, int]]:
    intervals: list[tuple[int, int, int]] = []
    for m in _REL_SIMPLE_EN_RE.finditer(s):
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        w = re.sub(r"\s+", " ", m.group(1).lower())
        spec = _SIMPLE_EN_OFFSETS.get(w)
        if spec is not None:
            intervals.append((_clamp_ord(ref_ord + spec[0]), _clamp_ord(ref_ord + spec[1]), spec[2]))

    for pattern, sign in ((_REL_AGO_EN_RE, -1), (_REL_IN_EN_RE, 1)):
        for m in pattern.finditer(s):
            if respect_negation and _is_span_negated(s, m.start()):
                continue
            n_s = m.group(1).lower()
            n_val = min(1000, int(n_s) if n_s.isdigit() else _WORD_NUM.get(n_s, 1))
            mult = {"day": 1, "week": 7, "month": 30, "year": 365}[m.group(2).lower()]
            center = ref_ord + sign * n_val * mult
            intervals.append((_clamp_ord(center - mult // 2), _clamp_ord(center + mult // 2), max(7, mult)))

    for m in _REL_ZH_RE.finditer(s):
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        w = m.group(1)
        spec = _SIMPLE_ZH_OFFSETS.get(w)
        if spec is not None:
            intervals.append((_clamp_ord(ref_ord + spec[0]), _clamp_ord(ref_ord + spec[1]), spec[2]))
        elif m.group(2) and m.group(3):
            n_val = min(1000, int(m.group(2)))
            mult = {"天": 1, "周": 7, "星期": 7, "个月": 30, "年": 365}[m.group(3)]
            center = ref_ord - n_val * mult
            intervals.append((_clamp_ord(center - mult // 2), _clamp_ord(center + mult // 2), max(7, mult)))
    return intervals


def _record_day_month_year(
    y: int | None,
    mo: int,
    d: int,
    intervals: list[tuple[int, int, int]],
    months: set[int],
    years: set[int],
) -> None:
    if y:
        try:
            o = date(y, mo, d).toordinal()
            intervals.append((o, o, 7))
            months.add(mo)
            years.add(y)
        except ValueError:
            pass
    else:
        try:
            date(2024, mo, d)
            months.add(mo)
        except ValueError:
            pass


def extract_temporal_anchors(
    text: Any,
    anchor_date: date | None,
    *,
    respect_negation: bool = False,
) -> dict[str, Any]:
    """Deterministically extract absolute/relative temporal intervals, months, years, weekdays.

    [A09] Hardening:
      - Invalid full calendar dates (e.g. `2024-02-30`, `February 30, 2024`, `2024年2月30日`) are
        consumed and rejected without falling back to bare year (`2024`) or month extraction.
      - When `respect_negation=True` (query-time extraction), matches preceded by a negation cue
        in the same clause (e.g. `不要看昨天的记录`, `no timeline please`) are suppressed.
    """
    intervals: list[tuple[int, int, int]] = []
    months: set[int] = set()
    years: set[int] = set()
    weekdays: set[int] = set()

    s = _safe_str(text)
    if not s:
        return {"intervals": intervals, "months": months, "years": years, "weekdays": weekdays}

    ref_year = anchor_date.year if anchor_date else None
    ref_ord = anchor_date.toordinal() if anchor_date else None
    consumed_spans: list[tuple[int, int]] = []

    for m in _ISO_DATE_LIKE_RE.finditer(s):
        consumed_spans.append((m.start(), m.end()))
        if not (respect_negation and _is_span_negated(s, m.start())):
            _record_day_month_year(int(m.group(1)), int(m.group(2)), int(m.group(3)), intervals, months, years)

    for m in _EN_MONTH_DAY_RE.finditer(s):
        consumed_spans.append((m.start(), m.end()))
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        mo = MONTH_MAP.get(m.group(1).lower())
        if mo:
            y = int(m.group(3)) if m.group(3) else ref_year
            _record_day_month_year(y, mo, int(m.group(2)), intervals, months, years)

    for m in _EN_DAY_MONTH_RE.finditer(s):
        consumed_spans.append((m.start(), m.end()))
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        mo = MONTH_MAP.get(m.group(2).lower())
        if mo:
            y = int(m.group(3)) if m.group(3) else ref_year
            _record_day_month_year(y, mo, int(m.group(1)), intervals, months, years)

    for m in _EN_MONTH_YEAR_RE.finditer(s):
        if _span_overlaps(m.start(), m.end(), consumed_spans):
            continue
        consumed_spans.append((m.start(), m.end()))
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        mo = MONTH_MAP.get(m.group(1).lower())
        if mo:
            y = int(m.group(2))
            months.add(mo)
            years.add(y)
            s_o, e_o = _month_range_ord(y, mo)
            intervals.append((s_o, e_o, 30))

    for m in _EN_MONTH_ONLY_RE.finditer(s):
        if _span_overlaps(m.start(), m.end(), consumed_spans) or (respect_negation and _is_span_negated(s, m.start())):
            continue
        mo = MONTH_MAP.get(m.group(1).lower())
        if mo:
            months.add(mo)

    for pattern, month_num in ((_EN_MAY_CONTEXT_RE, 5), (_EN_MARCH_CONTEXT_RE, 3)):
        for m in pattern.finditer(s):
            if not _span_overlaps(m.start(), m.end(), consumed_spans) and not (
                respect_negation and _is_span_negated(s, m.start())
            ):
                months.add(month_num)

    for m in _ZH_DATE_RE.finditer(s):
        consumed_spans.append((m.start(), m.end()))
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        y = int(m.group(1)) if m.group(1) else ref_year
        mo = int(m.group(2))
        d = int(m.group(3)) if m.group(3) else None
        if d is not None:
            _record_day_month_year(y, mo, d, intervals, months, years)
        else:
            months.add(mo)
            if y:
                years.add(y)
                s_o, e_o = _month_range_ord(y, mo)
                intervals.append((s_o, e_o, 30))

    for m in _YEAR_RE.finditer(s):
        if not _span_overlaps(m.start(), m.end(), consumed_spans) and not (
            respect_negation and _is_span_negated(s, m.start())
        ):
            years.add(int(m.group(1)))

    for m in _WEEKDAY_RE.finditer(s):
        if respect_negation and _is_span_negated(s, m.start()):
            continue
        tok = (m.group(1) or m.group(2) or "").lower()
        if tok in WEEKDAY_MAP:
            weekdays.add(WEEKDAY_MAP[tok])

    if ref_ord is not None:
        intervals.extend(_extract_relative_intervals(s, ref_ord, respect_negation=respect_negation))

    return {"intervals": intervals, "months": months, "years": years, "weekdays": weekdays}
