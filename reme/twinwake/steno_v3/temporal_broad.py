"""L1-Ch3 & L1-Ch4 Enhanced Engines: MemAnchor Temporal Timeline + Semantic Cross-Period Broad Coverage.

Addresses BEAM `event_ordering`, `summarization`, `temporal_reasoning` and ZH `时间推理 / 习惯规律`:
- Ch3 Enhanced: When a query asks about chronological order, intervals, or state evolution, builds a
  verified chronological timeline with physical dates and deterministic day-gap anchors (zero fabrication).
- Ch4 Enhanced: Combines dense semantic scores (0.65) + BM25F (0.35) inside Early (1/3) / Mid (2/3) /
  Late (3/3) buckets so macro summaries capture high-relevance facts across the entire history.
"""
from __future__ import annotations

import re
from typing import Mapping, Sequence

from .contracts import (
    AuthorizedRecord,
    AuthorizedView,
    ChannelKind,
    EvidenceItem,
    SpanRef,
)
from .l0_auth import parse_iso_timestamp

_TEMPORAL_ORDER_QUERY_RE = re.compile(
    r"(?:\b(?:order|chronological|sequence|timeline|earliest|latest|first|last|before|after|how\s+long|how\s+many\s+days|between|when\s+did)\b|"
    r"先后|顺序|时间线|最早|最晚|之前|之后|隔了几天|间隔|多久|什么时候|几号|哪天|排个序)",
    re.IGNORECASE,
)

_EVENT_UPDATE_RE = re.compile(
    r"(?:改为|改成|换成|改期|推迟|延后|提前到|取消|作废|不再|停用|更新为|最新决定|记住|以后都|务必|不要再|习惯|每天|每周|"
    r"\bchanged\s+to\b|\bswitched\s+to\b|\brescheduled\b|\bcancel(?:led|ed)\b|\bupdated\s+to\b|"
    r"\binstead\s+of\b|\bno\s+longer\b|\bfrom\s+now\s+on\b|\balways\b|\bnever\b|\bprefer\b|\bdecided\b)",
    re.IGNORECASE,
)


from .l1_channels import _BROAD_SUMMARY_RE

_EXPLICIT_ORDER_RE = re.compile(
    r"(?:按时间顺序|时间顺序|排一下|排个序|哪个先发生|哪个后发生|先后顺序|"
    r"\bchronological\s+order\b|\border\s+of\s+events\b)",
    re.IGNORECASE,
)


def is_temporal_order_query(query: str) -> bool:
    q = query or ""
    if _EXPLICIT_ORDER_RE.search(q):
        return True
    if _BROAD_SUMMARY_RE.search(q):
        return False
    return bool(_TEMPORAL_ORDER_QUERY_RE.search(q))


def _make_span(rec: AuthorizedRecord) -> SpanRef:
    return SpanRef(
        root_id=rec.record_id,
        path=rec.path,
        start_line=rec.start_line,
        end_line=rec.end_line,
        source_version=rec.source_version,
    )


def build_enhanced_event_channel(
    view: AuthorizedView,
    *,
    bm25_scores: Sequence[float],
    vec_scores: Sequence[float],
    status_map: Mapping[str, str],
) -> list[EvidenceItem]:
    """L1-Ch3: Combined Event/State Evolution + MemAnchor Chronological Timeline."""
    if not view.profile.enable_event_channel or not view.records:
        return []

    records = view.records
    temporal_mode = is_temporal_order_query(view.query)
    max_bm = max(bm25_scores) if bm25_scores else 0.0
    max_vc = max(vec_scores) if vec_scores else 0.0
    has_vec = max_vc > 1e-9

    scored: list[tuple[float, int, str]] = []
    for idx, rec in enumerate(records):
        body = rec.user_text or rec.raw_text
        if not body:
            continue
        n_bm = (bm25_scores[idx] / max_bm) if max_bm > 1e-9 else 0.0
        n_vc = (vec_scores[idx] / max_vc) if has_vec else 0.0
        rel = (0.65 * n_vc + 0.35 * n_bm) if has_vec else n_bm

        st = status_map.get(rec.record_id)
        explicit_event = bool(rec.extra.get("event_type") or rec.supersedes_ids or rec.extra.get("five4_op") or st)
        lexical_event = bool(_EVENT_UPDATE_RE.search(body))

        if temporal_mode:
            # In temporal/ordering queries, any dated relevant record is eligible for the timeline
            if not rec.timestamp:
                continue
            if rel < 0.35 and not explicit_event:
                continue
            ev_label = st or str(rec.extra.get("event_type") or "时间节点")
            scored.append((rel + (0.15 if explicit_event else 0.0), idx, ev_label))
        else:
            # Non-temporal queries: emit explicit state/update/directive events, or high-relevance
            # lexical directive/update/preference records (audit-clean RB-7 MemCell recovery).
            if explicit_event:
                ev_label = st or str(rec.extra.get("event_type") or rec.extra.get("five4_op") or "状态演进")
                scored.append((rel + 0.25, idx, ev_label))
            elif lexical_event and rel >= 0.48:
                scored.append((rel, idx, "偏好/指令演进"))

    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = scored[: (16 if temporal_mode else 8)]
    # Sort chronologically to form a clean timeline
    picked.sort(key=lambda x: (records[x[1]].timestamp or "", records[x[1]].turn or 0, records[x[1]].record_id))

    items: list[EvidenceItem] = []
    prev_dt = None
    for sc, idx, ev_label in picked:
        rec = records[idx]
        body = (rec.user_text or rec.raw_text).strip()
        cur_dt = parse_iso_timestamp(rec.timestamp)
        ts_tag = rec.timestamp[:10] if rec.timestamp else f"Turn#{rec.turn}"
        gap_note = ""
        if temporal_mode and cur_dt is not None and prev_dt is not None:
            days = (cur_dt.date() - prev_dt.date()).days
            if days > 0:
                gap_note = f" (+{days}天)"
        if cur_dt is not None:
            prev_dt = cur_dt

        snippet = body[:220] + ("…" if len(body) > 220 else "")
        line = f"[{ts_tag}{gap_note} | {ev_label}] {snippet}"
        items.append(
            EvidenceItem(
                item_id=f"ev:{rec.record_id}",
                channel=ChannelKind.EVENT,
                span=_make_span(rec),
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
                metadata={"event_type": ev_label, "temporal_mode": temporal_mode},
            )
        )
    return items


def build_enhanced_broad_channel(
    view: AuthorizedView,
    *,
    bm25_scores: Sequence[float],
    vec_scores: Sequence[float],
    top30_session_entropy: float,
    should_trigger: bool,
    per_segment_limit: int = 3,
) -> list[EvidenceItem]:
    """L1-Ch4: Semantic + Lexical Early / Mid / Late cross-period coverage (audit-clean MapReduce)."""
    if not view.profile.enable_broad_channel or not should_trigger or not view.records:
        return []

    records = view.records
    max_bm = max(bm25_scores) if bm25_scores else 0.0
    max_vc = max(vec_scores) if vec_scores else 0.0
    has_vec = max_vc > 1e-9

    indexed = list(range(len(records)))
    indexed.sort(
        key=lambda i: (records[i].timestamp or "", records[i].turn if records[i].turn is not None else 0, records[i].record_id)
    )
    n = len(indexed)
    c1 = max(1, n // 3)
    c2 = max(c1 + 1, (2 * n) // 3)
    buckets = (
        ("早期(1/3)", indexed[:c1]),
        ("中期(2/3)", indexed[c1:c2]),
        ("近期(3/3)", indexed[c2:]),
    )

    broad_items: list[EvidenceItem] = []
    for seg_label, seg_indices in buckets:
        if not seg_indices:
            continue
        seg_scored: list[tuple[float, int]] = []
        for idx in seg_indices:
            n_bm = (bm25_scores[idx] / max_bm) if max_bm > 1e-9 else 0.0
            n_vc = (vec_scores[idx] / max_vc) if has_vec else 0.0
            rel = (0.65 * n_vc + 0.35 * n_bm) if has_vec else n_bm
            seg_scored.append((rel, idx))
        seg_scored.sort(key=lambda x: (-x[0], x[1]))

        picked = 0
        for rel, idx in seg_scored:
            if picked >= per_segment_limit:
                break
            if rel <= 0.0 and picked > 0:
                continue
            rec = records[idx]
            body = (rec.user_text or rec.raw_text).strip()
            if not body:
                continue
            ts_str = rec.timestamp[:10] if rec.timestamp else f"Turn#{rec.turn}" if rec.turn is not None else "历史记录"
            snippet = body[:260] + ("…" if len(body) > 260 else "")
            broad_items.append(
                EvidenceItem(
                    item_id=f"broad:{seg_label}:{rec.record_id}",
                    channel=ChannelKind.BROAD,
                    span=_make_span(rec),
                    text=f"[{seg_label} | {ts_str}] {snippet}",
                    user_text="",
                    assistant_text="",
                    session_id=rec.session_id,
                    turn=rec.turn,
                    timestamp=rec.timestamp,
                    known_at=rec.known_at,
                    score=rel + 0.05,
                    entity_keys=rec.entity_keys,
                    supersedes_ids=rec.supersedes_ids,
                    allow_assistant_compress=False,
                    is_daily_index=rec.is_daily_index,
                    metadata={"segment": seg_label},
                )
            )
            picked += 1

    return broad_items
