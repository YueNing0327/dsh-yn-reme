"""Exact Chinese Gregorian date spans in a single utterance; no clock or writes.

Adapted from ReMe TwinWake l4_pack.py: Chinese numerals,
Monday-based weeks, month rollover and fixed offsets. The frozen renderer also
handles holidays and guesses month edges; neither belongs in this matcher.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta


_DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"两": 2, "〇": 0}
_ONE = "一二三四五六七八九"
_NUM_CHARS = rf"\d零〇{_ONE}两十廿百千万"
_NUM = rf"[{_NUM_CHARS}]{{1,7}}"
_SMALL = re.compile(rf"(?:[{_ONE}两]|(?:[{_ONE}]?十|廿)[{_ONE}]?)")
_HUNDREDS = re.compile(rf"([{_ONE}两])百(?:零([{_ONE}])|([{_ONE}]十[{_ONE}]?))?")


def _number(token: str) -> int:
    """Reject ranges/collocations such as 两三 and mixed partial numerals."""
    if token.isdecimal():
        return int(token)
    if m := _HUNDREDS.fullmatch(token):
        return _DIGIT[m[1]] * 100 + _number(m[2] or m[3] or "0")
    if not _SMALL.fullmatch(token):
        raise ValueError(token)
    if token.startswith("廿"):
        return 20 + _DIGIT.get(token[1:], 0)
    if "十" in token:
        left, _, right = token.partition("十")
        return _DIGIT.get(left, 1) * 10 + _DIGIT.get(right, 0)
    return _DIGIT[token]


_DAYS = {
    "大前天": -3, "大后天": 3, "前天": -2, "后天": 2, "前晚": -2,
    "昨天": -1, "昨日": -1, "昨晚": -1, "昨夜": -1, "昨早": -1, "昨晨": -1,
    "今天": 0, "今日": 0, "今早": 0, "今晨": 0, "今晚": 0, "今夜": 0,
    "明天": 1, "明日": 1, "明早": 1, "明晚": 1, "明晨": 1,
}
_YEARS = {"大前年": -3, "前年": -2, "去年": -1, "今年": 0, "明年": 1, "后年": 2, "大后年": 3}
_MOD = {"上上": -2, "上": -1, "本": 0, "这": 0, "下": 1, "下下": 2}
_WEEKDAY = {c: i for i, c in enumerate("一二三四五六日")} | {"天": 6}
_YEAR = rf"(?:{'|'.join(_YEARS)}|(?:\d{{4}}|[〇零{_ONE}]{{4}}) *年)"
_MODIFIER = "|".join(_MOD)
_WEEK = r"(?:周|星期|礼拜)"
_UNIT = rf"(?:天|日|个?{_WEEK})"
_DIR = r"(?:[之以]?[前后]|过后)"
_OF = r" *(?:的 *)?"

# Consume the whole syntactic anchor *before* validating the calendar date.
# In particular, an impossible 2/29 must not fall back to an internal offset.
_ANCHOR = re.compile(
    rf"(?:公历|阳历)?(?:"
    rf"(?P<iso>\d{{4}})(?P<sep>[-./])(?P<mm>\d{{1,2}})(?P=sep)(?P<dd>\d{{1,2}})(?!\d)"
    rf"|(?P<same>{_YEAR}){_OF}(?:今天|今日|这一天)"
    rf"|(?:(?P<year>{_YEAR}){_OF}(?:公历|阳历)?(?P<month>{_NUM}) *月|(?P<mod>{_MODIFIER})(?:一?个)?月)"
    rf"{_OF}(?:(?P<edge>最后[一1][天日]|第[一1][天日])|(?P<day>{_NUM}) *[号日]))"
    rf"|(?P<week>{_MODIFIER})(?:一?个)?{_WEEK}(?:(?P<weekend>末)的?{_WEEK}|的{_WEEK})?(?P<wd>[一二三四五六日天])"
    rf"|(?P<word>{'|'.join(_DAYS)})"
    rf"|(?P<wait>再过|过)?(?P<n>{_NUM}) *(?P<unit>{_UNIT}) *(?P<when>{_DIR})"
)
# 前/后第 N 天 excludes the anchor; (起)第 N 天 counts it as day one.
_SHIFT = re.compile(
    rf"{_OF}(?:(?P<sign>{_DIR}|[+＋加减-]){_OF}(?P<ordinal>第)?"
    rf"|(?P<inclusive>(?:(?:算起|起算|起|开始){_OF})?第)"
    rf"|(?={_NUM} *{_UNIT} *{_DIR}))"
    rf"(?P<n>{_NUM}) *(?P<unit>{_UNIT})(?: *(?P<when>{_DIR}))?"
)

_ALREADY = re.compile(rf"\s*[(（【\[]\s*(?:公历|阳历|\d{{4}}[-./年]|\d{{1,2}}月\d|{_WEEK}[一二三四五六天日])")
_IN_NOTE = re.compile(r"[(（【\[] *(?:公历[:：]? *)?$")
_UNCERTAIN = re.compile(r"(?:大约|大概|约莫|差不多|大致|可能|估计|也许)(?:是|在)? *$")
_FUZZY_END = re.compile(r" *(?:前后|左右|上下|附近|那几天|(?:的)?[前后]几天)")
_OTHER_CALENDAR = re.compile(r"(?:农历|阴历|旧历|夏历|闰) *(?:的 *)?$")
# An unknown event immediately before N天后 may be its anchor, not the
# utterance date. Require a phrase boundary or an explicit connective instead.
_REL_CONTEXT = re.compile(
    r"(?:[我你他她它们是在于到从将要等再就才或和与为请]|安排|定好|记得|距今|现在|应该|可以|计划|打算|准备|约定) *$"
)
_RANGE = re.compile(rf"[{_NUM_CHARS}] *(?:{_UNIT} *)?[-—~～至到.、/] *$")
_BAD_WEEK_END = re.compile(rf"(?:天(?!气)|日(?:内|后|前)|个|共|次|整天|[{_ONE}十](?![{_ONE}十]?[点时]))")
_INCOMPLETE = re.compile(
    rf"的(?:昨天|今天|明天|前天|后天)|(?:的)?(?:{_DIR}|再?过)(?:的)?第?几[日天周]"
    rf"|(?:的)?(?:{_DIR})?第?(?:[几半]|{_NUM}[来多余]){_UNIT}"
)


def _year(token: str, base: date | None) -> int:
    if token in _YEARS:
        if base is None:
            raise ValueError("no base")
        return base.year + _YEARS[token]
    digits = token[:-1].strip()
    return int(digits) if digits.isdecimal() else int("".join(str(_DIGIT[c]) for c in digits))


def _delta(m: re.Match[str], sign: str) -> int:
    count = _number(m["n"])
    if not count:
        raise ValueError("zero offset")
    if m["unit"] not in ("天", "日"):
        count *= 7
    return -count if sign.endswith(("前", "减", "-")) else count


def _resolve(m: re.Match[str], base: date | None) -> tuple[date, str]:
    if m["iso"]:
        return date(int(m["iso"]), int(m["mm"]), int(m["dd"])), "explicit"
    if m["year"] or m["mod"]:
        if m["year"]:
            y, month = _year(m["year"], base), _number(m["month"])
        elif base is not None:
            y, index = divmod(base.year * 12 + base.month - 1 + _MOD[m["mod"]], 12)
            month = index + 1
        else:
            raise ValueError("no base")
        if m["edge"]:
            day = calendar.monthrange(y, month)[1] if m["edge"].startswith("最后") else 1
            return date(y, month, day), "month_edge"
        kind = "explicit" if m["year"] and m["year"] not in _YEARS else "month_day"
        return date(y, month, _number(m["day"])), kind
    if base is None:
        raise ValueError("no base")
    if m["same"]:
        return base.replace(year=_year(m["same"], base)), "rel_year"
    if m["week"]:
        wd = _WEEKDAY[m["wd"]]
        if m["weekend"] and wd < 5:
            raise ValueError("not a weekend day")
        return base + timedelta(days=7 * _MOD[m["week"]] + wd - base.weekday()), "weekday"
    if m["word"]:
        return base + timedelta(days=_DAYS[m["word"]]), "rel_day"
    days = _delta(m, m["when"])
    return base + timedelta(days=days), "rel_day" if m["unit"] in ("天", "日") else "rel_week"


def _shift(anchor: date, m: re.Match[str]) -> date:
    if (m["sign"] or m["inclusive"]) and m["when"]:
        raise ValueError("two directions")
    if (m["ordinal"] or m["inclusive"]) and m["unit"] not in ("天", "日"):
        raise ValueError("ordinal week is not a date")
    days = _delta(m, m["sign"] or m["when"] or "后")
    return anchor + timedelta(days=days - int(bool(m["inclusive"])))


def _ambiguous(m: re.Match[str], left: str, right: str) -> bool:
    left = left.rstrip()
    if _UNCERTAIN.search(left) or _OTHER_CALENDAR.search(left):
        return True
    if m["n"]:
        if left and left[-1].isalnum() and not _REL_CONTEXT.search(left):
            return True
        return bool(_RANGE.search(left) or left.endswith(("相隔", "间隔", "持续", "连续"))
                    or (m["wait"] and m["when"].endswith("前"))
                    or right.startswith(("前", "后", "续", "遗症", "半段")))
    if m["week"] or m["mod"]:
        return (left.endswith(("上", "下", "每", "那")) or bool(m["week"] and _BAD_WEEK_END.match(right))
                or (m["wd"] == "六" and right.startswith("日")))
    if word := m["word"]:
        if re.search(r"(?:(?:年|月|周|星期|礼拜|天)[前后]?|那天|当天)的?$", left):
            return True
        if word in ("明天", "昨天", "今天") and right.startswith("气"):
            return True
        if word in ("前天", "后天", "前晚", "大前天", "大后天"):
            return bool(re.search(r"[大往以然最先背午今明休退之目提]$", left)
                        or re.match(r"[气冷热亮黑晴阴雨雪堂院生性]", right))
        return word.startswith("今") and left.endswith("如")
    if _IN_NOTE.search(left):
        return True
    if m["iso"] and (re.search(r"[a-zA-Z]$", left) or re.match(r"[a-zA-Z]|[-./]\d", right)):
        return True
    return bool(re.search(rf"[{_NUM_CHARS}每]$", left))


def find(text: str, base: date | None) -> list[tuple[int, int, date, str]]:
    """Return ordered, non-overlapping (start, exclusive end, Gregorian date, kind)."""
    if isinstance(base, datetime):
        base = base.date()
    hits = []
    consumed = 0
    for m in _ANCHOR.finditer(text):
        lo, hi = m.span()
        if lo < consumed:
            continue
        shift = _SHIFT.match(text, hi) if not m["n"] else None
        if shift:
            hi = shift.end()
            if shift["inclusive"] and lo and text[lo - 1] in "从自":
                lo -= 1
        consumed = hi
        if _ambiguous(m, text[max(0, lo - 24):lo], text[m.end():m.end() + 8]):
            continue
        if (_ALREADY.match(text, hi) or _FUZZY_END.match(text, hi)
                or _INCOMPLETE.match(text, hi) or _SHIFT.match(text, hi)):
            continue
        try:
            target, kind = _resolve(m, base)
            if shift:
                target, kind = _shift(target, shift), "offset"
        except (ValueError, OverflowError):
            continue
        hits.append((lo, hi, target, kind))
    return hits
