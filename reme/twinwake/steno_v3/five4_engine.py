"""L1-Ch2 Five4 Native Engine: Clockwork (due/reschedule/cancel-mute), Links (head resolution), and OLD->NEW status labels.

Hard invariants:
- Consumes ONLY L0 `AuthorizedView` (never touches raw disk, never bypasses auth/revocation/cutoff).
- Cancelled/completed reminders NEVER emit active `【今日事项线索】` (preserves Y restraint),
  while their verbatim history remains queryable when explicitly asked.
- Head Resolution: hitting an outdated record automatically pulls its latest verified superseding head
  into anchored dependencies so outdated values never masquerade as current truth.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import re
import threading
from typing import Any, Mapping, Sequence

from .contracts import (
    AuthorizedRecord,
    AuthorizedView,
    ChannelKind,
    EvidenceItem,
    SpanRef,
)
from .l0_auth import parse_iso_timestamp

_ABS_DATE_RE = re.compile(r"(?P<y>\d{4})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})[日号]?")
_MD_DATE_RE = re.compile(r"(?<!\d)(?P<m>\d{1,2})月(?P<d>\d{1,2})[日号]")

_CANCEL_RE = re.compile(
    r"(?:取消|作废|不用去|不去了|别提醒|不用提醒|撤销|算了不|已经完成|已完成|办完了|搞定了|"
    r"\bcancel(?:led|ed)?\b|\bcall\s+off\b|\bno\s+longer\s+need\b|\bdon't\s+remind\b|\bcompleted\b|\bdone\b)",
    re.IGNORECASE,
)
_RESCHEDULE_RE = re.compile(
    r"(?:改期|改为|改成|推迟到|延后到|提前到|换成|调整到|改到|"
    r"\b(?:reschedul(?:ed|e)|(?:moved|postponed|changed|switched)\s+to)\b)",
    re.IGNORECASE,
)
_SCHEDULE_RE = re.compile(
    r"(?:提醒我|记得|预约|开会|复查|面试|航班|火车|高铁|截止|到期|体检|聚餐|约定|日程|待办|"
    r"培训|挂号|考试|答辩|"
    r"\bremind\b|\bappointment\b|\bmeeting\b|\bdeadline\b|\bdue\b|\bflight\b|\bschedule\b)",
    re.IGNORECASE,
)

# Standard astronomical Chinese Lunar New Year (Spring Festival Day 1) dates 2000-2035
_CNY_DATES: dict[int, date] = {
    2000: date(2000, 2, 5), 2001: date(2001, 1, 24), 2002: date(2002, 2, 12), 2003: date(2003, 2, 1),
    2004: date(2004, 1, 22), 2005: date(2005, 2, 9), 2006: date(2006, 1, 29), 2007: date(2007, 2, 18),
    2008: date(2008, 2, 7), 2009: date(2009, 1, 26), 2010: date(2010, 2, 14), 2011: date(2011, 2, 3),
    2012: date(2012, 1, 23), 2013: date(2013, 2, 10), 2014: date(2014, 1, 31), 2015: date(2015, 2, 19),
    2016: date(2016, 2, 8), 2017: date(2017, 1, 28), 2018: date(2018, 2, 16), 2019: date(2019, 2, 5),
    2020: date(2020, 1, 25), 2021: date(2021, 2, 12), 2022: date(2022, 2, 1), 2023: date(2023, 1, 22),
    2024: date(2024, 2, 10), 2025: date(2025, 1, 29), 2026: date(2026, 2, 17), 2027: date(2027, 2, 6),
    2028: date(2028, 1, 26), 2029: date(2029, 2, 13), 2030: date(2030, 2, 3), 2031: date(2031, 1, 23),
    2032: date(2032, 2, 11), 2033: date(2033, 1, 31), 2034: date(2034, 2, 19), 2035: date(2035, 2, 8),
}
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CN_MD_RE = re.compile(
    r"(?P<m>十二|十一|十|[一二三四五六七八九]|\d{1,2})月"
    r"(?P<d>三十一|三十|二十[一二三四五六七八九]|二十|十[一二三四五六七八九]|十|[一二三四五六七八九]|\d{1,2})[日号]"
)
_WEEKDAY_RE = re.compile(r"(?P<prefix>下下|下|这|本)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天])")
_FESTIVAL_OFFSET_RE = re.compile(r"(?P<fest>春节|除夕|元旦|国庆)(?P<dir>前|后)(?P<num>[一二两三四五六七八九十]|\d{1,2})天")
_SENT_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_PAST_RECAP_RE = re.compile(
    r"(?:(?:开|办|买|写|做|吃|改|跑|交|发|打)完了|结束了|已经去|去过了|刚才|昨晚|今早|昨天|"
    r"今天这一天|今天上午|今天下午|今天晚上|本来|原本|没去成|好久没见|上回|以前|打了电话|"
    r"(?:像|跟).{1,8}似的)",
    re.IGNORECASE,
)
_EMOTIONAL_DISTRESS_RE = re.compile(
    r"(?:难受|委屈|想哭|崩溃|自责|烦死了|先别劝我|不想说话|吵架)",
    re.IGNORECASE,
)
_USER_RULE_RE = re.compile(
    r"(?:(?:下次|以后)(?:听)?我说|我说)[“\"「『']?(?P<phrase>[\u4e00-\u9fff]{2,6})[”\"」』']?(?:的时候|时|，|,).{0,35}(?:你(?:得|要|就|别|追问|提醒|问))",
)


def _parse_cn_int(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    if s in _CN_NUM:
        return _CN_NUM[s]
    if s == "十":
        return 10
    if s.startswith("十") and len(s) == 2 and s[1] in _CN_NUM:
        return 10 + _CN_NUM[s[1]]
    if s == "二十":
        return 20
    if s.startswith("二十") and len(s) == 3 and s[2] in _CN_NUM:
        return 20 + _CN_NUM[s[2]]
    if s == "三十":
        return 30
    if s == "三十一":
        return 31
    return None


def resolve_dates_v3(text: str, base_dt: datetime | None) -> list[date]:
    """Resolve explicit, relative, weekday, weekend, and standard festival offset dates."""
    if not text:
        return []
    out: list[date] = []
    for m in _ABS_DATE_RE.finditer(text):
        try:
            out.append(date(int(m.group("y")), int(m.group("m")), int(m.group("d"))))
        except ValueError:
            pass
    if base_dt is not None:
        base_d = base_dt.date()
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
        for m in _FESTIVAL_OFFSET_RE.finditer(text):
            fest = m.group("fest")
            num = _parse_cn_int(m.group("num"))
            if num is None:
                continue
            sign = -1 if m.group("dir") == "前" else 1
            anchor: date | None = None
            if fest in ("春节", "除夕"):
                for yr in (base_d.year, base_d.year + 1):
                    cny = _CNY_DATES.get(yr)
                    if cny and (cny - base_d).days >= -15:
                        anchor = cny - timedelta(days=1) if fest == "除夕" else cny
                        break
            elif fest == "元旦":
                anchor = date(base_d.year, 1, 1)
                if (anchor - base_d).days < -30:
                    anchor = date(base_d.year + 1, 1, 1)
            elif fest == "国庆":
                anchor = date(base_d.year, 10, 1)
                if (anchor - base_d).days < -30:
                    anchor = date(base_d.year + 1, 10, 1)
            if anchor is not None:
                out.append(anchor + timedelta(days=sign * num))
        if "大后天" in text:
            out.append(base_d + timedelta(days=3))
        if "后天" in text and "大后天" not in text:
            out.append(base_d + timedelta(days=2))
        if "明天" in text or "明日" in text or re.search(r"\btomorrow\b", text, re.IGNORECASE):
            out.append(base_d + timedelta(days=1))
        if "今天" in text or "今日" in text or re.search(r"\btoday\b", text, re.IGNORECASE):
            out.append(base_d)
        for m in _WEEKDAY_RE.finditer(text):
            pref = m.group("prefix") or ""
            target_wd = _WEEKDAY_MAP[m.group("wd")]
            cur_wd = base_d.weekday()
            monday_this_week = base_d - timedelta(days=cur_wd)
            if pref == "下下":
                out.append(monday_this_week + timedelta(days=14 + target_wd))
            elif pref == "下":
                out.append(monday_this_week + timedelta(days=7 + target_wd))
            elif pref in ("这", "本"):
                out.append(monday_this_week + timedelta(days=target_wd))
            else:
                diff = (target_wd - cur_wd) % 7
                out.append(base_d + timedelta(days=diff))
        if re.search(r"(?<!上)(?<!上个)周末", text):
            cur_wd = base_d.weekday()
            if cur_wd < 5:
                sat = base_d + timedelta(days=(5 - cur_wd))
                out.append(sat)
                out.append(sat + timedelta(days=1))
    return list(dict.fromkeys(out))


def is_distress_or_venting(question: str) -> bool:
    return bool(_EMOTIONAL_DISTRESS_RE.search(question or ""))


def match_user_interaction_rule(rec: AuthorizedRecord, question: str) -> bool:
    u = rec.user_text or (rec.raw_text if rec.extra.get("_note_body") else "")
    q = (question or "").strip()
    if not u or not q or len(q) > 45:
        return False
    for m in _USER_RULE_RE.finditer(u):
        phrase = m.group("phrase")
        if phrase and phrase in q:
            return True
    return False


def _resolve_relative_date(text: str, base_dt: datetime | None) -> date | None:
    """Resolve explicit or relative dates anchored strictly to the physical record timestamp."""
    if not text:
        return None
    m = _ABS_DATE_RE.search(text)
    if m:
        try:
            return date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
        except ValueError:
            pass
    if base_dt is not None:
        base_d = base_dt.date()
        m2 = _MD_DATE_RE.search(text)
        if m2:
            try:
                cand = date(base_d.year, int(m2.group("m")), int(m2.group("d")))
                return cand
            except ValueError:
                pass
        if "大后天" in text:
            return base_d + timedelta(days=3)
        if "后天" in text:
            return base_d + timedelta(days=2)
        if "明天" in text or "明日" in text or re.search(r"\btomorrow\b", text, re.IGNORECASE):
            return base_d + timedelta(days=1)
        if "今天" in text or "今日" in text or re.search(r"\btoday\b", text, re.IGNORECASE):
            return base_d
    return None


def _item_topic_key(rec: AuthorizedRecord) -> str | None:
    f4_item = str(rec.extra.get("five4_item") or "").strip()
    if f4_item:
        return f"item:{f4_item}"
    if rec.entity_keys:
        return f"ent:{rec.entity_keys[0]}"
    return None


_CANCEL_FLAG_CACHE_MAXSIZE = 32768
_CANCEL_FLAG_CACHE_LOCK = threading.Lock()
_CANCEL_FLAG_CACHE: OrderedDict[tuple[str, int], bool] = OrderedDict()


def _text_has_cancel_cue(source_version: str, txt: str) -> bool:
    if not txt:
        return False
    if source_version:
        key = (source_version, len(txt))
        with _CANCEL_FLAG_CACHE_LOCK:
            cached = _CANCEL_FLAG_CACHE.get(key)
            if cached is not None:
                _CANCEL_FLAG_CACHE.move_to_end(key)
                return cached
        val = bool(_CANCEL_RE.search(txt))
        with _CANCEL_FLAG_CACHE_LOCK:
            _CANCEL_FLAG_CACHE[key] = val
            _CANCEL_FLAG_CACHE.move_to_end(key)
            while len(_CANCEL_FLAG_CACHE) > _CANCEL_FLAG_CACHE_MAXSIZE:
                _CANCEL_FLAG_CACHE.popitem(last=False)
        return val
    return bool(_CANCEL_RE.search(txt))


def _utc_instant(timestamp: str | None) -> datetime | None:
    # Follow L0's UTC convention for naive timestamps; don't guess a time from a malformed date prefix.
    stamp = parse_iso_timestamp(timestamp, strict=True)
    try:
        return stamp.astimezone(timezone.utc) if stamp is not None else None
    except OverflowError:  # Offset crosses the representable year boundary.
        return None


def chronology_key(timestamp: str | None, turn: int | None, identifier: str) -> tuple[bool, datetime | None, int, str]:
    instant = _utc_instant(timestamp)
    return instant is not None, instant, turn or 0, identifier


def _is_later(new: AuthorizedRecord, old: AuthorizedRecord) -> bool:
    before, after = _utc_instant(old.timestamp), _utc_instant(new.timestamp)
    if before is not None and after is not None and before != after:
        return before < after
    # IDs stabilize display order but are not evidence of an update.
    return old.turn is not None and new.turn is not None and old.turn < new.turn


def _already_superseded(old_id: str, new_id: str, superseded_by: Mapping[str, list[str]]) -> bool:
    """Check for a reverse path, including indirect explicit corrections."""
    if old_id not in superseded_by:
        return False
    stack = list(superseded_by[old_id])
    seen: set[str] = set()
    while stack:
        current = stack.pop()
        if current == new_id:
            return True
        if current not in seen:
            seen.add(current)
            stack.extend(superseded_by.get(current, ()))
    return False


def build_links_and_status(
    records: Sequence[AuthorizedRecord],
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]], dict[str, str]]:
    """Build bidirectional correction/update graph + OLD/NEW status tags across L0 authorized records.

    Returns:
      - supersedes_map: new_rid -> tuple of old_rids it supersedes
      - head_map: old_rid -> tuple of newer head_rids (for Head Resolution)
      - status_map: rid -> 'superseded' | 'latest_update' | 'cancelled'
    """
    ordered = sorted(records, key=lambda r: chronology_key(r.timestamp, r.turn, r.record_id))
    explicit = [r for r in ordered if r.supersedes_ids or r.extra.get("five4_target")]
    by_id = set()
    by_path: dict[str, list[str]] = defaultdict(list)
    if explicit:
        for r in ordered:
            by_id.add(r.record_id)
            if r.path:
                by_path[r.path].append(r.record_id)
    supersedes_map: dict[str, list[str]] = defaultdict(list)
    superseded_by: dict[str, list[str]] = defaultdict(list)
    status_map: dict[str, str] = {}

    # 1. Explicit supersedes_ids & five4_target links (matches record_id or normalized path)
    for rec in explicit:
        targets: list[str] = list(rec.supersedes_ids)
        f4_target = str(rec.extra.get("five4_target") or "").strip()
        if f4_target and f4_target not in targets:
            targets.append(f4_target)
        for raw_target in targets:
            resolved_ids: list[str] = []
            if raw_target in by_id:
                resolved_ids.append(raw_target)
            else:
                norm_t = raw_target.replace("\\", "/").strip()
                if norm_t in by_path:
                    resolved_ids.extend(by_path[norm_t])
            for old_id in resolved_ids:
                if old_id != rec.record_id:
                    if old_id not in supersedes_map[rec.record_id]:
                        supersedes_map[rec.record_id].append(old_id)
                    if rec.record_id not in superseded_by[old_id]:
                        superseded_by[old_id].append(rec.record_id)

    # 2. Implicit same-topic update/cancel chain (chronological order, same five4_item or entity_key)
    last_by_topic: dict[str, AuthorizedRecord] = {}
    for rec in ordered:
        topic = _item_topic_key(rec)
        txt = rec.user_text or rec.raw_text
        op = str(rec.extra.get("five4_op") or "").strip().lower()
        is_cancel = op in ("cancel", "delete", "retract", "done", "complete") or _text_has_cancel_cue(
            rec.source_version, txt
        )
        if is_cancel:
            status_map[rec.record_id] = "cancelled"
        if not topic:
            continue
        previous = last_by_topic.get(topic)
        if not previous or previous.record_id in supersedes_map.get(rec.record_id, ()):
            last_by_topic[topic] = rec
            continue
        if _already_superseded(rec.record_id, previous.record_id, superseded_by):
            # The explicit head must remain the predecessor for the next update, even on a timestamp tie.
            continue
        last_by_topic[topic] = rec
        is_update = op in ("update", "replace", "reschedule", "correct", "correction") or bool(
            _RESCHEDULE_RE.search(txt)
        )
        if (is_update or is_cancel) and previous.record_id != rec.record_id and _is_later(rec, previous):
            supersedes_map[rec.record_id].append(previous.record_id)
            superseded_by[previous.record_id].append(rec.record_id)

    # 3. Resolve transitive heads (Head Resolution: old -> latest active/cancelled head)
    head_map: dict[str, tuple[str, ...]] = {}
    for old_id in superseded_by:
        status_map[old_id] = "superseded"
        visited: set[str] = set()
        stack = list(superseded_by[old_id])
        heads: list[str] = []
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            nxt = superseded_by.get(cur)
            if nxt:
                stack.extend(nxt)
            else:
                heads.append(cur)
        if heads:
            head_map[old_id] = tuple(heads)
            for h in heads:
                if status_map.get(h) != "cancelled":
                    status_map[h] = "latest_update"

    return (
        {k: tuple(v) for k, v in supersedes_map.items()},
        head_map,
        status_map,
    )


def evaluate_clockwork_clue(
    rec: AuthorizedRecord,
    *,
    now_dt: datetime,
    status: str | None,
    query_target_dates: Sequence[date] = (),
    suppress_due_for_empathy: bool = False,
) -> str:
    """Evaluate whether a record warrants an active `【今日事项线索】` without violating Y restraint.

    - Cancelled / superseded records NEVER fire an active reminder clue.
    - Explicit `date_clue_text` from verified Five4 metadata passes through if not cancelled/superseded.
    - Sentence-level schedule+date co-occurrence with past-recap exclusion and emotional restraint gate.
    """
    if status in ("cancelled", "superseded"):
        return ""
    explicit = str(rec.extra.get("date_clue_text") or "").strip()
    if explicit:
        return explicit

    rec_dt = parse_iso_timestamp(rec.timestamp)
    if rec_dt is None:
        return ""
    now_d = now_dt.date()
    age_days = (now_d - rec_dt.date()).days
    if age_days < 0 or age_days > 14:
        return ""

    due_window = set() if suppress_due_for_empathy else {now_d, now_d + timedelta(days=1)}
    conflict_targets = {d for d in query_target_dates if d > now_d + timedelta(days=1)}
    if not due_window and not conflict_targets:
        return ""

    for s in _schedule_sentences(rec.user_text, rec.assistant_text, rec.raw_text):
        cand_dates = resolve_dates_v3(s, rec_dt)
        for d in cand_dates:
            if d < rec_dt.date():
                continue
            if d == rec_dt.date() and rec_dt.date() != now_d:
                continue
            if d in due_window:
                delta = (d - now_d).days
                tag = "今日" if delta == 0 else "明日"
                snippet = s[:100] + ("…" if len(s) > 100 else "")
                return f"[{d.isoformat()} ({tag}事项)] {snippet}"
            if d in conflict_targets:
                snippet = s[:100] + ("…" if len(s) > 100 else "")
                return f"[{d.isoformat()} (日程冲突线索)] {snippet}"
    return ""



@lru_cache(maxsize=16384)
def _schedule_sentences(user: str, assistant: str, raw: str) -> tuple[str, ...]:
    """Memoize text-only regex work, not the dates, status, empathy gate or clue."""
    matches = []
    for role, text in (("user", user or (raw if not assistant else "")), ("assistant", assistant)):
        if not text:
            continue
        for sentence in _SENT_SPLIT_RE.split(text):
            s = sentence.strip()
            if not s or _CANCEL_RE.search(s) or _PAST_RECAP_RE.search(s):
                continue
            if not (_SCHEDULE_RE.search(s) or _RESCHEDULE_RE.search(s)):
                continue
            if role == "assistant" and not re.search(r"(?:答应|提醒你)", s):
                continue
            matches.append(s)
    return tuple(matches)
