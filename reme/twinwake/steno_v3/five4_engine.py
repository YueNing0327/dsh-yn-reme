"""L1-Ch2 Five4 Native Engine: Clockwork (due/reschedule/cancel-mute), Links (head resolution), and OLD->NEW status labels.

Hard invariants:
- Consumes ONLY L0 `AuthorizedView` (never touches raw disk, never bypasses auth/revocation/cutoff).
- Cancelled/completed reminders NEVER emit active `【今日事项线索】` (preserves Y restraint),
  while their verbatim history remains queryable when explicitly asked.
- Head Resolution: hitting an outdated record automatically pulls its latest verified superseding head
  into anchored dependencies so outdated values never masquerade as current truth.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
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

_ABS_DATE_RE = re.compile(r"(?P<y>\d{4})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})[日号]?")
_MD_DATE_RE = re.compile(r"(?<!\d)(?P<m>\d{1,2})月(?P<d>\d{1,2})[日号]")

_CANCEL_RE = re.compile(
    r"(?:取消|作废|不用去|不去了|别提醒|不用提醒|撤销|算了不|已经完成|已完成|办完了|搞定了|"
    r"\bcancel(?:led|ed)?\b|\bcall\s+off\b|\bno\s+longer\s+need\b|\bdon't\s+remind\b|\bcompleted\b|\bdone\b)",
    re.IGNORECASE,
)
_RESCHEDULE_RE = re.compile(
    r"(?:改期|改为|改成|推迟到|延后到|提前到|换成|调整到|改到|"
    r"\breschedul(?:ed|e)\b|\bmoved\s+to\b|\bpostponed\s+to\b|\bchanged\s+to\b|\bswitched\s+to\b)",
    re.IGNORECASE,
)
_SCHEDULE_RE = re.compile(
    r"(?:提醒我|记得|预约|开会|复查|面试|航班|火车|高铁|截止|到期|体检|聚餐|约定|日程|待办|"
    r"\bremind\b|\bappointment\b|\bmeeting\b|\bdeadline\b|\bdue\b|\bflight\b|\bschedule\b)",
    re.IGNORECASE,
)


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


def build_links_and_status(
    records: Sequence[AuthorizedRecord],
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]], dict[str, str]]:
    """Build bidirectional correction/update graph + OLD/NEW status tags across L0 authorized records.

    Returns:
      - supersedes_map: new_rid -> tuple of old_rids it supersedes
      - head_map: old_rid -> tuple of newer head_rids (for Head Resolution)
      - status_map: rid -> 'superseded' | 'latest_update' | 'cancelled'
    """
    ordered = sorted(
        records,
        key=lambda r: (r.timestamp or "", r.turn if r.turn is not None else 0, r.record_id),
    )
    by_id = {r.record_id: r for r in ordered}
    supersedes_map: dict[str, list[str]] = defaultdict(list)
    superseded_by: dict[str, list[str]] = defaultdict(list)
    status_map: dict[str, str] = {}

    # 1. Explicit supersedes_ids & five4_target links
    for rec in ordered:
        targets: list[str] = list(rec.supersedes_ids)
        f4_target = str(rec.extra.get("five4_target") or "").strip()
        if f4_target and f4_target not in targets:
            targets.append(f4_target)
        for old_id in targets:
            if old_id in by_id and old_id != rec.record_id:
                if old_id not in supersedes_map[rec.record_id]:
                    supersedes_map[rec.record_id].append(old_id)
                if rec.record_id not in superseded_by[old_id]:
                    superseded_by[old_id].append(rec.record_id)

    # 2. Implicit same-topic update/cancel chain (chronological order, same five4_item or entity_key)
    last_by_topic: dict[str, str] = {}
    for rec in ordered:
        topic = _item_topic_key(rec)
        txt = rec.user_text or rec.raw_text
        op = str(rec.extra.get("five4_op") or "").strip().lower()
        is_cancel = op in ("cancel", "delete", "retract", "done", "complete") or bool(_CANCEL_RE.search(txt))
        is_update = op in ("update", "replace", "reschedule") or bool(_RESCHEDULE_RE.search(txt))
        if topic and topic in last_by_topic and (is_update or is_cancel):
            prev_id = last_by_topic[topic]
            if prev_id != rec.record_id:
                if prev_id not in supersedes_map[rec.record_id]:
                    supersedes_map[rec.record_id].append(prev_id)
                if rec.record_id not in superseded_by[prev_id]:
                    superseded_by[prev_id].append(rec.record_id)
        if is_cancel:
            status_map[rec.record_id] = "cancelled"
        if topic:
            last_by_topic[topic] = rec.record_id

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
) -> str:
    """Evaluate whether a record warrants an active `【今日事项线索】` without violating Y restraint.

    - Cancelled / superseded records NEVER fire an active reminder clue.
    - Explicit `date_clue_text` from verified Five4 metadata passes through if not cancelled/superseded.
    - Otherwise only fires when a scheduled/due date falls within [now_date, now_date + 1 day].
    """
    if status in ("cancelled", "superseded"):
        return ""
    explicit = str(rec.extra.get("date_clue_text") or "").strip()
    if explicit:
        return explicit

    txt = rec.user_text or rec.raw_text
    if not txt or _CANCEL_RE.search(txt):
        return ""
    if not (_SCHEDULE_RE.search(txt) or _RESCHEDULE_RE.search(txt)):
        return ""

    rec_dt = parse_iso_timestamp(rec.timestamp)
    due_d = _resolve_relative_date(txt, rec_dt)
    if due_d is None:
        return ""

    now_d = now_dt.date()
    delta_days = (due_d - now_d).days
    if 0 <= delta_days <= 1:
        tag = "今日" if delta_days == 0 else "明日"
        snippet = txt[:90] + ("…" if len(txt) > 90 else "")
        return f"[{due_d.isoformat()} ({tag}事项)] {snippet}"
    return ""
