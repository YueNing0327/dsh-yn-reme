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


from .bilingual_temporal import (
    build_bilingual_event_channel,
    is_bilingual_temporal_query,
)
from .l1_channels import _BROAD_SUMMARY_RE
from .l4_renderer import _get_cl100k_encoder, count_tokens

_MILESTONE_SIGNAL_RE = re.compile(
    r"(?:\$\d+|\d+%|\b\d{4}\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}\b|"
    r"\b(?:decided|switched|changed|completed|finished|filed|budget|deadline|milestone|sprint|resolved|upgraded|hired|planned|registered|attended)\b|"
    r"决定|改为|改成|完成|预算|截止|里程碑|计划|报名|参加)",
    re.IGNORECASE,
)

_CHITCHAT_RE = re.compile(
    r"^(?:thanks|thank you|got it|sounds good|ok cool|great|awesome|sure|ok|okay|nice|cool|好的|谢谢|收到|明白|嗯嗯?|哈哈)[!！.,，。\s]*$",
    re.IGNORECASE,
)


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Strictly truncate text to <= max_tokens using cl100k_base (bilingual safe)."""
    if not text or max_tokens <= 0:
        return ""
    enc = _get_cl100k_encoder()
    if enc is not None:
        toks = enc.encode_ordinary(text)
        if len(toks) <= max_tokens:
            return text
        cut = enc.decode(toks[:max_tokens]).rstrip("\ufffd \t\n")
        return cut + "…"
    if count_tokens(text) <= max_tokens:
        return text
    lo, hi = 1, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count_tokens(text[:mid]) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def is_temporal_order_query(query: str) -> bool:
    q = query or ""
    if is_bilingual_temporal_query(q):
        # Explicit ordering / temporal span queries take priority over Broad summary
        from .bilingual_temporal import _EXPLICIT_ORDER_RE
        if _EXPLICIT_ORDER_RE.search(q):
            return True
        if _BROAD_SUMMARY_RE.search(q):
            return False
        return True
    return False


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
    external_rank_scores: Mapping[str, float] | None = None,
    date_window_note: str | None = None,
) -> list[EvidenceItem]:
    """L1-Ch3: Bilingual MemAnchor Chronological Timeline (Track A3) + Non-Temporal State Evolution."""
    if not view.profile.enable_event_channel or not view.records:
        return []

    if is_temporal_order_query(view.query):
        return build_bilingual_event_channel(
            view,
            bm25_scores=bm25_scores,
            vec_scores=vec_scores,
            status_map=status_map,
            external_rank_scores=external_rank_scores,
            date_window_note=date_window_note,
        )

    records = view.records
    max_bm = max(bm25_scores) if bm25_scores else 0.0
    max_vc = max(vec_scores) if vec_scores else 0.0
    has_vec = max_vc > 1e-9

    note_view = any(r.extra.get("_note_body") for r in records)
    scored: list[tuple[float, int, str]] = []
    for idx, rec in enumerate(records):
        body = rec.user_text or rec.raw_text
        if not body:
            continue
        n_bm = (bm25_scores[idx] / max_bm) if max_bm > 1e-9 else 0.0
        n_vc = (vec_scores[idx] / max_vc) if has_vec else 0.0
        rel = (0.65 * n_vc + 0.35 * n_bm) if has_vec else n_bm

        st = status_map.get(rec.record_id)
        # An inferred status (e.g. a completion verb) is not itself relevance.
        declared = rec.extra.get("status") if rec.extra.get("_note_body") else None
        if note_view and not declared and rel <= 0.0 and rec.record_id not in (external_rank_scores or {}):
            st = None
        explicit_event = bool(
            rec.extra.get("event_type") or rec.supersedes_ids or rec.extra.get("five4_op") or declared or st
        )
        if explicit_event:
            ev_label = st or str(rec.extra.get("event_type") or rec.extra.get("five4_op") or declared or "状态演进")
            scored.append((rel + 0.25, idx, ev_label))
        elif rel >= 0.48 and _EVENT_UPDATE_RE.search(body):
            scored.append((rel, idx, "偏好/指令演进"))

    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = scored[:8]
    picked.sort(key=lambda x: (records[x[1]].timestamp or "", records[x[1]].turn or 0, records[x[1]].record_id))

    items: list[EvidenceItem] = []
    for sc, idx, ev_label in picked:
        rec = records[idx]
        body = (rec.user_text or rec.raw_text).strip()
        ts_tag = rec.timestamp[:10] if rec.timestamp else f"Turn#{rec.turn}"
        snippet = body[:220] + ("…" if len(body) > 220 else "")
        items.append(
            EvidenceItem(
                item_id=f"ev:{rec.record_id}",
                channel=ChannelKind.EVENT,
                span=_make_span(rec),
                text=f"[{ts_tag} | {ev_label}] {snippet}",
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
                metadata={"event_type": ev_label, "temporal_mode": False},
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
    per_segment_limit: int = 6,
    max_snippet_tokens: int = 85,
) -> list[EvidenceItem]:
    """L1-Ch4: Safe Broad-v2.1 (5-bucket session-diversified Round-Robin with strict token truncation).

    Produces up to 6 redundant candidates per bucket with NO L2 pre-filtering; L3 deduplicates
    against actually packed P1 roots and caps at 3 per bucket under supplement_floor=600.
    """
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
    nb = 5 if n >= 5 else max(1, n)
    if nb == 5:
        seg_names = ("Early(1/5)", "Early-Mid(2/5)", "Mid(3/5)", "Late-Mid(4/5)", "Late(5/5)")
    else:
        seg_names = tuple(f"Seg({b+1}/{nb})" for b in range(nb))

    buckets: list[tuple[str, list[int]]] = []
    for b in range(nb):
        lo = (b * n) // nb
        hi = ((b + 1) * n) // nb if b + 1 < nb else n
        if lo < hi:
            buckets.append((seg_names[b], indexed[lo:hi]))

    per_bucket_lists: list[list[EvidenceItem]] = []
    for seg_label, seg_indices in buckets:
        seg_scored: list[tuple[float, int]] = []
        for idx in seg_indices:
            rec = records[idx]
            body = (rec.user_text or rec.raw_text).strip()
            if not body or _CHITCHAT_RE.match(body) or count_tokens(body) < 6:
                continue
            n_bm = (bm25_scores[idx] / max_bm) if max_bm > 1e-9 else 0.0
            n_vc = (vec_scores[idx] / max_vc) if has_vec else 0.0
            has_ms = 1.0 if _MILESTONE_SIGNAL_RE.search(body) else 0.0
            len_bonus = min(1.0, count_tokens(body) / 60.0)
            rel = (
                (0.50 * n_vc + 0.35 * n_bm + 0.10 * has_ms + 0.05 * len_bonus)
                if has_vec
                else (0.78 * n_bm + 0.22 * has_ms)
            )
            seg_scored.append((rel, idx))
        seg_scored.sort(key=lambda x: (-x[0], x[1]))

        picked_indices: list[tuple[float, int]] = []
        seen_local: set[str] = set()
        used_sessions: set[str] = set()

        # Pass 1: session diversity first (max 1 per session per bucket)
        for rel, idx in seg_scored:
            if len(picked_indices) >= per_segment_limit:
                break
            rec = records[idx]
            sid = rec.session_id or ""
            if sid and sid in used_sessions:
                continue
            if sid:
                used_sessions.add(sid)
            seen_local.add(rec.record_id)
            picked_indices.append((rel, idx))

        # Pass 2: fill remaining slots if fewer unique sessions exist
        if len(picked_indices) < per_segment_limit:
            for rel, idx in seg_scored:
                if len(picked_indices) >= per_segment_limit:
                    break
                rec = records[idx]
                if rec.record_id in seen_local:
                    continue
                seen_local.add(rec.record_id)
                picked_indices.append((rel, idx))

        b_items: list[EvidenceItem] = []
        for rel, idx in picked_indices:
            rec = records[idx]
            body = (rec.user_text or rec.raw_text).strip()
            ts_str = rec.timestamp[:10] if rec.timestamp else (f"Turn#{rec.turn}" if rec.turn is not None else "历史记录")
            snippet = _truncate_to_tokens(body, max_snippet_tokens)
            turn_tag = f" | Turn #{rec.turn}" if rec.turn is not None else ""
            b_items.append(
                EvidenceItem(
                    item_id=f"broad:{seg_label}:{rec.record_id}",
                    channel=ChannelKind.BROAD,
                    span=_make_span(rec),
                    text=f"[{seg_label} | {ts_str}{turn_tag}] {snippet}",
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
        if b_items:
            per_bucket_lists.append(b_items)

    # Round-Robin interleave across buckets so tight 600-tok budgets cover all 5 periods first
    broad_items: list[EvidenceItem] = []
    max_len = max((len(lst) for lst in per_bucket_lists), default=0)
    for k in range(max_len):
        for lst in per_bucket_lists:
            if k < len(lst):
                broad_items.append(lst[k])
    return broad_items
