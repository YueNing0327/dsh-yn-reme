"""Ground date expressions in the source message's clock, without reading wall time."""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re

from .calendar_zh import holidays, relative

@dataclass(frozen=True, slots=True)
class Anchor:
    start: int
    stop: int
    day: date
    kind: str

    def matches(self, local: date) -> bool:
        if local < self.day:
            return False
        if self.kind == "weekly":
            return local.weekday() == self.day.weekday()
        if self.kind == "monthly":
            return local.day == self.day.day
        if self.kind == "daily":
            return True
        if self.kind == "annual":
            return (local.month, local.day) == (self.day.month, self.day.day)
        return self.day == local


def instant(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("timezone required")
    if not 2 <= value.year <= 9997 or abs(value.utcoffset()) > timedelta(hours=14):
        raise ValueError("invalid civil clock")
    return value


def _month(base: date, shift: int, day: int = 1) -> date:
    year, month = divmod(base.year * 12 + base.month - 1 + shift, 12)
    return date(year, month+1, day or calendar.monthrange(year, month+1)[1])


def _next(base: date, month: int, day: int) -> date:
    return date(base.year + int((month, day) < (base.month, base.day)), month, day)


_WEEKDAYS = "一二三四五六日"
_WEEKDAYS_EN = "monday tuesday wednesday thursday friday saturday sunday".split()
_MONTHS_EN = "january february march april may june july august september october november december".split()
_MONTH_NAME = "(?:" + "|".join(_MONTHS_EN+[m[:3] for m in _MONTHS_EN]) + ")"
_NUMERIC = r"[零〇一二三四五六七八九十两廿卅0-9]{1,3}"
_CHINESE_DATES = re.compile(
    rf"(?P<monthly>每(?:个)?月)的?(?P<monthly_day>{_NUMERIC})[日号]"
    r"|(?P<daily>每天|每日|天天|每晚|每早)"
    r"|(?<![上下这本那])(?P<weekly>每(?:个)?)?(?:周|星期|礼拜)(?P<weekday>[一二三四五六日天])(?![天日])"
    r"|(?<![上去前0-9一二三四五六七八九十])(?P<which>下下个?|下个?|这个?|本)?月(?P<edge>底|末|初一|的?最后一[天日])"
    rf"|(?<![年月第\-0-9零一二三四五六七八九十腊正农冬])(?P<month>{_NUMERIC})月(?P<day>{_NUMERIC})(?:[日号]|(?![零一二三四五六七八九十0-9天周个月点]))"
    rf"|(?<![年月第0-9零一二三四五六七八九十])(?P<day_only>{_NUMERIC})[日号](?!线|楼|房|车|机|路|前的|后)"
    r"|(?P<four>大大后天)"
    rf"|(?P<after>再过|过)(?P<after_days>{_NUMERIC})天"
    rf"|(?<=约了)(?P<booked_days>{_NUMERIC})天后"
)
_ENGLISH_DATES = re.compile(
    r"\b(?:(?P<relative>(?:the )?day after tomorrow|tomorrow|tonight|today|every day|daily)"
    r"|(?P<week>every |next |this )?(?P<weekday>"+"|".join(_WEEKDAYS_EN)+r")"
    r"|(?P<offset>in\s+(?P<count>[0-9]{1,3}|one|two|three|four|five|six|seven)\s+(?P<unit>day|week)s?)"
    r"|(?P<edge>end of (?:this |the |next )?month|month[- ]end)"
    rf"|(?:(?P<month>{_MONTH_NAME})\.? +(?P<day>[0-9]{{1,2}})(?:st|nd|rd|th)?"
    rf"|(?P<day_first>[0-9]{{1,2}})(?:st|nd|rd|th)? +(?:of +)?(?P<month_second>{_MONTH_NAME}))"
    r"(?:(?:, ?| +)(?P<year>[\d]{4}))?)\b", re.IGNORECASE
)
_YEAR_PREFIX = re.compile(r"(?:[0-9零〇一二三四五六七八九]{4}年|[去明今前后]年)(?:的)?(?:阳历|公历|阴历|农历)?$")
_BARE_FESTIVAL = re.compile(
    "(?:" + "|".join(re.escape(s) for s in sorted(holidays._NAMES, key=lambda x: (-len(x),x))
                     if s not in holidays.TERMS) +
    r"|大年初[一二三四五六七八九十]|(?:农历|阴历)(?:闰)?[正冬腊一二三四五六七八九十0-9]{1,2}月|[正冬腊]月)"
)
_ANNUAL = re.compile(r"每年|年年|annually|every year", re.I)
_CLOCK = re.compile(
    rf"(?P<period>早上|早晨|清晨|明早|今早|上午|中午|下午|傍晚|晚上|明晚|今晚|夜里|凌晨)?\s*(?P<hour>{_NUMERIC})"
    rf"(?:(?:点|時|时)(?:(?P<half>半)|(?P<after>{_NUMERIC})(?:分)?)?|[:：](?P<minute>[0-9]{{2}}))(?![0-9])"
    r"(?:\s*(?P<meridiem>a\.?m\.?|p\.?m\.?))?"
    r"|(?<!\d)(?P<h12>[0-9]{1,2})\s*(?P<ampm>[ap]\.?m\.?)(?![a-z])", re.I
)
_PERIODS = (
    (re.compile(r"早晨|清晨|今早|明早|早上|上午|\bmorning\b", re.I), 719),
    (re.compile(r"中午|\bnoon\b", re.I), 839),
    (re.compile(r"下午|\bafternoon\b", re.I), 1079),
    (re.compile(r"傍晚|今晚|明晚|晚上|夜里|\bevening\b|\btonight\b", re.I), 1439)
)


def latest_minute(text: str) -> int | None:
    """Last minute a proactive recall may be useful. No invented exact appointment time."""
    times = list(_CLOCK.finditer(text))
    if times:
        m = times[-1]
        hour = holidays.integer(m['hour'] or m['h12'])
        minute = 30 if m['half'] else holidays.integer(m['minute'] or m['after'] or '0')
        if hour is None or minute is None or hour > 23 or minute > 59:
            return -1
        period = m["period"] or ""
        suffix = (m["meridiem"] or m["ampm"] or "").lower()
        if suffix and not 1 <= hour <= 12:
            return -1
        if period in ("下午","傍晚","晚上","明晚","今晚","夜里") or suffix.startswith("p"):
            if hour < 12:
                hour += 12
        elif period == "中午" and hour < 5:
            hour += 12
        elif (period in ("凌晨","上午","早上") or suffix.startswith("a")) and hour == 12:
            hour = 0
        return hour*60 + minute
    for expression, minute in _PERIODS:
        if expression.search(text):
            return minute
    return None


def _bare_calendar(text: str, base: date):
    for item in _BARE_FESTIVAL.finditer(text):
        start = item.start()
        if _YEAR_PREFIX.search(text[:start]):
            continue
        lunar = item[0].endswith("月")
        years = range(base.year-int(lunar), base.year+2)
        choices = []
        for year in years:
            prefix = f"{year}年"
            found, _ = holidays.find(prefix+text[start:start+38],base)
            for left, right, day, kind in found:
                if left == 0 and day >= base and (day-base).days <= 366:
                    choices.append(Anchor(start,start+right-len(prefix),day,kind))
        if choices:
            yield min(choices,key=lambda x:x.day)


def find(text: str, base: date) -> tuple[Anchor, ...]:
    """Drop overlapping suffixes, invalid dates, and ambiguous or out-of-year one-offs."""
    anchors = []
    annual = bool(_ANNUAL.search(text))

    def add(start, stop, day, kind):
        if any(x.start < stop and x.stop > start for x in anchors):
            return
        if day is None or not 1 <= day.year <= 9999:
            return
        anchors.append(Anchor(start,stop,day,kind))

    items, reserved = holidays.find(text,base)
    for start, stop, day, kind in items:
        add(start,stop,day,kind)
    for item in _bare_calendar(text,base):
        add(item.start,item.stop,item.day,item.kind)
    for start, stop, day, kind in relative.find(text,base):
        if any(left < stop and right > start for left,right in reserved):
            continue
        add(start,stop,day,kind)
    for m in _CHINESE_DATES.finditer(text):
        start,stop = m.span()
        if any(left < stop and right > start for left,right in reserved):
            continue
        try:
            kind = "civil"
            if m["monthly"]:
                daynum = holidays.integer(m['monthly_day'])
                day = _month(base,int(base.day > daynum),daynum)
                kind = "monthly"
            elif m["daily"]:
                day, kind = base, "daily"
            elif m["weekday"]:
                index = _WEEKDAYS.index(m["weekday"].replace("天","日"))
                day = base + timedelta(days=(index-base.weekday()) % 7)
                kind = "weekly" if m["weekly"] else "weekday"
            elif m["edge"]:
                shift = (m['which'] or "").count("下")
                day = _month(base,shift,int(m["edge"]=="初一"))
                kind = "month_edge"
            elif m["month"]:
                if _YEAR_PREFIX.search(text[:start]) or text[:start].endswith(("阴历","农历","闰")):
                    continue
                day = _next(base,holidays.integer(m["month"]),holidays.integer(m["day"]))
                kind = "annual" if annual else "month_day"
            elif m["day_only"]:
                if re.search(r"(?:上|下|本|这)个?月的?$",text[:start]):
                    continue
                day = base.replace(day=holidays.integer(m["day_only"]))
            elif m["four"]:
                day = base + timedelta(days=4)
            elif m["booked_days"]:
                day = base + timedelta(days=holidays.integer(m["booked_days"]))
            else:
                day = base + timedelta(days=holidays.integer(m["after_days"]))
            add(start,stop,day,kind)
        except (ValueError,OverflowError,TypeError):
            continue
    for m in _ENGLISH_DATES.finditer(text):
        try:
            kind = "english"
            if m["relative"]:
                word = m["relative"].lower()
                day = base + timedelta(days=2 if word.endswith("after tomorrow") else int(word=="tomorrow"))
                if word in ("daily","every day"):
                    kind = "daily"
            elif m["weekday"]:
                index = _WEEKDAYS_EN.index(m["weekday"].lower())
                mod = (m["week"] or "").lower()
                shift = index-base.weekday()
                day = base + timedelta(days=shift+(7 if mod=="next " else 0) if mod in ("next ","this ") else shift % 7)
                if mod=="every ":
                    kind="weekly"
            elif m["offset"]:
                number = m["count"].lower()
                amount = int(number) if number.isdecimal() else "one two three four five six seven".split().index(number)+1
                day = base+timedelta(days=amount*(7 if m["unit"].lower()=="week" else 1))
            elif m["edge"]:
                day = _month(base,int("next" in m["edge"].lower()),0)
            else:
                monthstr = (m["month"] or m["month_second"])[:3].lower()
                month = next(i+1 for i,n in enumerate(_MONTHS_EN) if n[:3]==monthstr)
                daynum = int(m["day"] or m["day_first"])
                day = date(int(m["year"]),month,daynum) if m["year"] else _next(base,month,daynum)
                if annual:
                    kind="annual"
            add(m.start(),m.end(),day,kind)
        except (ValueError, OverflowError):
            continue
    return tuple(sorted(anchors,key=lambda x:x.start))
