"""L4 Single-Pass Renderer, Exact Cost Oracle, and Pre-Commit Revocation Gate.

Invariants:
- Sole producer of final prompt text across the entire Steno v3 pipeline.
- `dry_run_tokens()` is the exact same rendering path used for final delivery (0 BPE drift).
- Enforces pre-commit live revocation check (fail-closed; stale packets are NEVER delivered).
- Produces span-level `DeliveredSpan` proving each item's exact character offset and verbatim user integrity.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import re
from typing import Mapping, Sequence

from .contracts import (
    AuthorizedView,
    DeliveredSpan,
    EvidenceItem,
    PackingPlan,
    RenderReceipt,
    StageTrace,
)
from .five4_engine import chronology_key
from .l0_auth import verify_commit_authorization

ANTI_FABRICATION_CONTRACT = (
    "【作答契约】\n"
    "1. 若用户提问中的数字、日期或前提与上述记忆冲突，先明确指出并纠偏，不顺着错误前提推算。\n"
    "2. 作答时自然带出与问题紧邻的关键数字、金额、规格、对象关系及动作/未落地状态。\n"
    "3. 若记忆未记载相关细节，或已过计划/约定日期但无后续结果记录，如实说明未知或暂无后续，严禁编造。"
)

_INLINE_DATE_NOTE_RE = re.compile(r"[(（]\s*\d{4}-\d{2}-\d{2}(?:\s+周[一二三四五六日])?\s*[)）]")


@lru_cache(maxsize=1)
def _get_cl100k_encoder():
    try:
        import tiktoken  # type: ignore

        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


def count_tokens(text: str) -> int:
    """Count tokens using cl100k_base encode_ordinary (matches ReMe & D12P), with safe fallback."""
    if not text:
        return 0
    enc = _get_cl100k_encoder()
    if enc is not None:
        return len(enc.encode_ordinary(text))
    # Conservative fallback if tiktoken is unavailable in minimal environment
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk * 1.5 + other / 3.5))


def strip_inline_dates(text: str) -> str:
    return _INLINE_DATE_NOTE_RE.sub("", text or "")


_STATUS_LABELS = {
    "superseded": "历史旧值→已被更新",
    "latest_update": "最新生效",
    "cancelled": "已取消",
}


class DisplayOverrides(dict[str, str]):
    """Keep the existing folded-text mapping separate from the compact header mask.

    Only IDs present at the native commit may be marked. A later insertion
    always gets a full header, even if it precedes every original turn.
    """

    def __init__(self, folded: Mapping[str, str], compact_ids: frozenset[str] = frozenset()) -> None:
        super().__init__(folded)
        self.compact_ids = compact_ids


def _format_item_block(item: EvidenceItem, text_overrides: Mapping[str, str]) -> str:
    st_tag = item.metadata.get("status_tag") if isinstance(item.metadata, Mapping) else None
    st_suffix = f" | {_STATUS_LABELS[st_tag]}" if st_tag in _STATUS_LABELS else ""
    ts = item.timestamp or ""

    if item.channel.value in ("dialogue", "neighbor", "recent"):
        if item.item_id in text_overrides:
            # Compressed override already contains structured User/Assistant lines
            body = text_overrides[item.item_id]
            prefix = f"[{ts}{st_suffix}] " if ts else (f"[{_STATUS_LABELS[st_tag]}] " if st_suffix else "")
            return f"{prefix}{body}" if prefix else body
        parts: list[str] = []
        if item.user_text:
            tag = f"[user @ {ts}{st_suffix}]" if ts else f"[user{st_suffix}]"
            parts.append(f"{tag} {item.user_text}")
        if item.assistant_text:
            compact = (
                item.user_text
                and isinstance(text_overrides, DisplayOverrides)
                and item.item_id in text_overrides.compact_ids
            )
            tag = f"[assistant @ {ts}]" if ts and not compact else "[assistant]"
            parts.append(f"{tag} {item.assistant_text}")
        if parts:
            return "\n".join(parts)
        tag = f"[{ts or item.item_id}{st_suffix}]"
        # Raw daily notes have no speaker. Keep their date hint with the same
        # authorized span, without presenting the note as a user quote.
        clue = f"{item.date_clue_text} " if item.date_clue_text else ""
        return f"{tag} {clue}{item.text}"

    meta_parts: list[str] = []
    if ts:
        meta_parts.append(ts[:16])
    if item.turn is not None:
        meta_parts.append(f"第{item.turn}轮")
    if item.span.path:
        loc = f"{item.span.path}#L{item.span.start_line}" if item.span.start_line > 0 else item.span.path
        meta_parts.append(loc)
    if st_tag in _STATUS_LABELS:
        meta_parts.append(_STATUS_LABELS[st_tag])
    header = f"[{' | '.join(meta_parts)}]" if meta_parts else f"[{item.item_id}]"
    body = text_overrides.get(item.item_id, item.text)
    if item.channel.value == "verbatim" and item.user_text and not body.startswith("用户："):
        body = f"用户：{body}"
    return f"{header}\n{body}"


def render_draft(
    *,
    p1_primary: Sequence[EvidenceItem],
    p1_anchored: Sequence[EvidenceItem],
    p2_verbatim: Sequence[EvidenceItem],
    p2_date_clues: Sequence[tuple[str, tuple[str, ...]]],
    p2_events: Sequence[EvidenceItem],
    p2_broad: Sequence[EvidenceItem],
    p3_neighbors: Sequence[EvidenceItem],
    p3_recent: Sequence[EvidenceItem],
    text_overrides: Mapping[str, str],
    include_contract: bool = True,
    contradiction_pairs: Sequence[tuple[EvidenceItem, EvidenceItem]] = (),
) -> tuple[str, tuple[DeliveredSpan, ...]]:
    """Pure single-pass renderer shared by L3 Cost Oracle and L4 Final Delivery."""
    sections: list[tuple[str, list[tuple[EvidenceItem | None, str]]]] = []

    if p2_broad:
        sections.append(
            (
                "【跨时段主题事实脉络（早/中/晚三时段覆盖，细节以原话为准）】",
                [(it, it.text) for it in p2_broad],
            )
        )

    # RB-6 chronological presentation: items compete by relevance in L2/L3, then display
    # primaries + P3 neighbors together in strict chronological/turn order so causal chains stay contiguous.
    ordered_mem = sorted(
        (*p1_primary, *p3_neighbors),
        key=lambda it: chronology_key(it.timestamp, it.turn, it.item_id),
    )
    mem_entries: list[tuple[EvidenceItem | None, str]] = [
        (it, _format_item_block(it, text_overrides)) for it in ordered_mem
    ]
    if mem_entries:
        sections.append(("【相关记忆】", mem_entries))

    if p2_events:
        sections.append(
            (
                "【关键状态与事件演进】",
                [(it, it.text) for it in p2_events],
            )
        )

    verbatim_all = list(p1_anchored) + list(p2_verbatim)
    if verbatim_all:
        sections.append(
            (
                "【相关用户原话】" if all(it.user_text for it in verbatim_all) else "【相关原文】",
                [(it, _format_item_block(it, text_overrides)) for it in verbatim_all],
            )
        )

    # Atomic date clues: only render if every cited item_id or root_id is actually present
    present_keys = (
        {it.item_id for it in p1_primary}
        | {it.span.root_id for it in p1_primary}
        | {it.item_id for it in verbatim_all}
        | {it.span.root_id for it in verbatim_all}
    )
    valid_clues = [
        clue_text
        for clue_text, cited in p2_date_clues
        if clue_text.strip() and cited and all(cid in present_keys for cid in cited)
    ]
    if valid_clues:
        sections.append(("【今日事项线索】", [(None, c) for c in valid_clues]))

    if p3_recent:
        sections.append(
            (
                "【最近对话】",
                [(it, _format_item_block(it, text_overrides)) for it in p3_recent],
            )
        )

    if contradiction_pairs:
        clines = []
        for a, b in contradiction_pairs:
            clines.append(
                f"- EARLIER ({(a.timestamp or '')[:10]} | Turn #{a.turn}): \"{_claim_text(a)[:130]}\"\n"
                f"- LATER   ({(b.timestamp or '')[:10]} | Turn #{b.turn}): \"{_claim_text(b)[:130]}\""
            )
        sections.append(
            (
                "[Potential Self-Contradiction Detected (Compare EARLIER vs LATER)]",
                [(None, c) for c in clines],
            )
        )

    if include_contract and sections:
        sections.append(("", [(None, ANTI_FABRICATION_CONTRACT)]))

    if not sections:
        return "", ()

    out_chunks: list[str] = []
    spans: list[DeliveredSpan] = []
    cursor = 0

    for sec_idx, (title, entries) in enumerate(sections):
        if sec_idx > 0:
            out_chunks.append("\n\n")
            cursor += 2
        if title:
            out_chunks.append(title + "\n")
            cursor += len(title) + 1
        for e_idx, (item, block_text) in enumerate(entries):
            if e_idx > 0:
                sep = "\n" if title in ("【跨时段主题事实脉络（早/中/晚三时段覆盖，细节以原话为准）】", "【关键状态与事件演进】", "【今日事项线索】") else "\n\n"
                out_chunks.append(sep)
                cursor += len(sep)
            start = cursor
            out_chunks.append(block_text)
            cursor += len(block_text)
            end = cursor
            if item is not None:
                user_intact = True
                if item.user_text:
                    user_intact = item.user_text in block_text or item.user_text in strip_inline_dates(block_text)
                spans.append(
                    DeliveredSpan(
                        item_id=item.item_id,
                        channel=item.channel.value,
                        root_id=item.span.root_id,
                        source_version=item.span.source_version,
                        char_start=start,
                        char_end=end,
                        user_verbatim_intact=user_intact,
                    )
                )

    return "".join(out_chunks), tuple(spans)


def dry_run_tokens(
    *,
    p1_primary: Sequence[EvidenceItem],
    p1_anchored: Sequence[EvidenceItem],
    p2_verbatim: Sequence[EvidenceItem],
    p2_date_clues: Sequence[tuple[str, tuple[str, ...]]],
    p2_events: Sequence[EvidenceItem],
    p2_broad: Sequence[EvidenceItem],
    p3_neighbors: Sequence[EvidenceItem],
    p3_recent: Sequence[EvidenceItem],
    text_overrides: Mapping[str, str],
    include_contract: bool = True,
) -> int:
    text, _ = render_draft(
        p1_primary=p1_primary,
        p1_anchored=p1_anchored,
        p2_verbatim=p2_verbatim,
        p2_date_clues=p2_date_clues,
        p2_events=p2_events,
        p2_broad=p2_broad,
        p3_neighbors=p3_neighbors,
        p3_recent=p3_recent,
        text_overrides=text_overrides,
        include_contract=include_contract,
    )
    return count_tokens(text)


_POLAR_VERIFY_Q_RE = re.compile(
    r"(?:^\s*(?:Have|Has|Did|Do|Does|Was|Were)\s+(?:I|we|U)\b|\b(?:ever|before)\s*\??\s*$|有没有|是否|曾经)",
    re.IGNORECASE,
)
_NEG_CLAIM_RE = re.compile(
    r"(?:\b(?:i've|i\s+have)\s+never\b|\bnever\s+(?:used|attended|done|made|tested|fixed|listened|enrolled|obtained|worked|implemented|tried|had|been|invited|watched)\b|"
    r"\bhaven't\s+(?:used|attended|done|made|tested|fixed|listened|enrolled|obtained|worked|implemented|tried|been)\b|"
    r"\bnot\s+attended\b|\bfirst\s+time\b|从未|从来没有|没参加过|没用过|没做过|没测过)",
    re.IGNORECASE,
)
_CONTRADICTION_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had", "was", "were", "are", "you", "your",
    "can", "could", "would", "should", "will", "just", "about", "into", "over", "some", "more", "very", "also",
    "been", "being", "what", "when", "where", "which", "how", "why", "who", "all", "any", "not", "but", "they",
    "them", "their", "our", "out", "now", "before", "after", "never", "ever", "kinda", "want", "wanting", "need",
    "help", "make", "sure", "trying", "thinking", "wondering", "really", "actually", "still", "like", "project",
    "process", "something", "anything",
    "没有", "有没有", "是否", "曾经", "什么", "怎么", "这个", "那个", "之前", "以后", "一直", "从来", "去过", "用过",
}


def _is_salient_cr_token(tok: str) -> bool:
    if tok in _CONTRADICTION_STOPWORDS:
        return False
    if len(tok) >= 3:
        return True
    return len(tok) == 2 and any("\u4e00" <= ch <= "\u9fff" for ch in tok)


def _claim_text(item: EvidenceItem) -> str:
    """Only explicit user speech or the literal body of an unattributed Markdown note."""
    return (item.user_text or (item.text if item.metadata.get("_note_body") else "")).strip()


def _detect_self_contradictions(items: Sequence[EvidenceItem], query: str) -> list[tuple[EvidenceItem, EvidenceItem]]:
    if not _POLAR_VERIFY_Q_RE.search(query or ""):
        return []
    from .l1_channels import bilingual_tokens

    q_toks = {t for t in bilingual_tokens(query) if _is_salient_cr_token(t)}
    if not q_toks:
        return []
    neg_items, pos_items = [], []
    for it in items:
        ut = _claim_text(it)
        if not ut:
            continue
        toks = {t for t in bilingual_tokens(ut) if _is_salient_cr_token(t)}
        q_ov = toks & q_toks
        if not q_ov:
            continue
        if _NEG_CLAIM_RE.search(ut):
            neg_items.append((it, toks, q_ov))
        else:
            pos_items.append((it, toks, q_ov))
    neg_items.sort(key=lambda x: (-len(x[2]), x[0].turn or 0))
    pairs: list[tuple[EvidenceItem, EvidenceItem]] = []
    used_neg: set[str] = set()
    for nit, ntoks, nq in neg_items:
        if nit.span.root_id in used_neg:
            continue
        best = None
        best_sc = 0
        for pit, ptoks, pq in pos_items:
            if pit.span.root_id == nit.span.root_id:
                continue
            shared = ntoks & ptoks
            q_shared = nq & pq
            if len(q_shared) >= 1 and len(shared) >= 2:
                sc = len(q_shared) * 5 + len(shared)
                if sc > best_sc:
                    best_sc = sc
                    best = pit
        if best is not None:
            a, b = sorted((best, nit), key=lambda x: (x.timestamp or "", x.turn or 0))
            pairs.append((a, b))
            used_neg.add(nit.span.root_id)
    return pairs[:2]


def commit_and_render(
    view: AuthorizedView,
    plan: PackingPlan,
    *,
    l1_counts: Mapping[str, int],
    l2_primary_ids: tuple[str, ...],
    l2_dropped: Mapping[str, str],
    elapsed_ms: float = 0.0,
) -> RenderReceipt:
    """L4 Commit Gate: re-verify live authorization, render once, verify <= budget."""
    all_items = (
        list(plan.p1_primary)
        + list(plan.p1_anchored)
        + list(plan.p2_verbatim)
        + list(plan.p2_events)
        + list(plan.p2_broad)
        + list(plan.p3_neighbors)
        + list(plan.p3_recent)
    )
    auth_ok, revoked_item_ids = verify_commit_authorization(view, all_items)
    if not auth_ok:
        rev_set = set(revoked_item_ids)
        # Fail-closed: strip revoked items and any date clues citing them; never serve stale packet
        p1_primary = tuple(it for it in plan.p1_primary if it.item_id not in rev_set)
        p1_anchored = tuple(it for it in plan.p1_anchored if it.item_id not in rev_set)
        p2_verbatim = tuple(it for it in plan.p2_verbatim if it.item_id not in rev_set)
        p2_events = tuple(it for it in plan.p2_events if it.item_id not in rev_set)
        p2_broad = tuple(it for it in plan.p2_broad if it.item_id not in rev_set)
        primary_roots = {it.span.root_id for it in p1_primary}
        p3_neighbors = tuple(
            it for it in plan.p3_neighbors
            if it.item_id not in rev_set and (not it.anchor_ids or primary_roots.intersection(it.anchor_ids))
        )
        p3_recent = tuple(it for it in plan.p3_recent if it.item_id not in rev_set)
        present_keys = (
            {it.item_id for it in (*p1_primary, *p1_anchored, *p2_verbatim)}
            | {it.span.root_id for it in (*p1_primary, *p1_anchored, *p2_verbatim)}
        )
        p2_date_clues = tuple(
            (clue, cited)
            for clue, cited in plan.p2_date_clues
            if cited and all(cid in present_keys for cid in cited)
        )
        dropped_merged = dict(plan.dropped_reasons)
        for rid in revoked_item_ids:
            dropped_merged[rid] = "commit_gate_revoked"
        clean_plan = replace(
            plan,
            p1_primary=p1_primary,
            p1_anchored=p1_anchored,
            p2_verbatim=p2_verbatim,
            p2_date_clues=p2_date_clues,
            p2_events=p2_events,
            p2_broad=p2_broad,
            p3_neighbors=p3_neighbors,
            p3_recent=p3_recent,
            dropped_reasons=dropped_merged,
        )
        text, spans = render_draft(
            p1_primary=p1_primary,
            p1_anchored=p1_anchored,
            p2_verbatim=p2_verbatim,
            p2_date_clues=p2_date_clues,
            p2_events=p2_events,
            p2_broad=p2_broad,
            p3_neighbors=p3_neighbors,
            p3_recent=p3_recent,
            text_overrides=plan.text_overrides,
            include_contract=view.profile.include_contract,
        )
        tok = count_tokens(text)
        if tok > view.profile.total_budget:
            trace = StageTrace(
                request_id=view.request_id,
                profile_name=view.profile.name,
                l0_admitted=len(view.records),
                l0_rejected=view.rejected_by_l0,
                l1_channel_counts=l1_counts,
                l2_primary_ids=l2_primary_ids,
                l2_dropped=l2_dropped,
                l3_dropped=dropped_merged,
                delivered_spans=(),
                commit_ok=False,
                commit_reject_reason=f"hard_budget_exceeded_after_revoke:{tok}>{view.profile.total_budget}",
                elapsed_ms=elapsed_ms,
            )
            return RenderReceipt(
                text="",
                final_tokens=0,
                plan=clean_plan,
                trace=trace,
                commit_ok=False,
                commit_reject_reason=trace.commit_reject_reason,
            )
        trace = StageTrace(
            request_id=view.request_id,
            profile_name=view.profile.name,
            l0_admitted=len(view.records),
            l0_rejected=view.rejected_by_l0,
            l1_channel_counts=l1_counts,
            l2_primary_ids=l2_primary_ids,
            l2_dropped=l2_dropped,
            l3_dropped=dropped_merged,
            delivered_spans=spans,
            commit_ok=True,
            commit_reject_reason=f"revoked_stripped:{','.join(revoked_item_ids)}",
            elapsed_ms=elapsed_ms,
        )
        return RenderReceipt(
            text=text,
            final_tokens=tok,
            plan=clean_plan,
            trace=trace,
            commit_ok=True,
            commit_reject_reason=trace.commit_reject_reason,
        )

    cpairs = _detect_self_contradictions(plan.p1_primary, view.query) if plan.p1_primary else []
    text, spans = render_draft(
        p1_primary=plan.p1_primary,
        p1_anchored=plan.p1_anchored,
        p2_verbatim=plan.p2_verbatim,
        p2_date_clues=plan.p2_date_clues,
        p2_events=plan.p2_events,
        p2_broad=plan.p2_broad,
        p3_neighbors=plan.p3_neighbors,
        p3_recent=plan.p3_recent,
        text_overrides=plan.text_overrides,
        include_contract=view.profile.include_contract,
        contradiction_pairs=cpairs,
    )
    tok = count_tokens(text)
    if tok > view.profile.total_budget and cpairs:
        # Fallback cleanly inside single renderer without contradiction pairs if surplus is tight
        text, spans = render_draft(
            p1_primary=plan.p1_primary,
            p1_anchored=plan.p1_anchored,
            p2_verbatim=plan.p2_verbatim,
            p2_date_clues=plan.p2_date_clues,
            p2_events=plan.p2_events,
            p2_broad=plan.p2_broad,
            p3_neighbors=plan.p3_neighbors,
            p3_recent=plan.p3_recent,
            text_overrides=plan.text_overrides,
            include_contract=view.profile.include_contract,
        )
        tok = count_tokens(text)
    if tok > view.profile.total_budget:
        trace = StageTrace(
            request_id=view.request_id,
            profile_name=view.profile.name,
            l0_admitted=len(view.records),
            l0_rejected=view.rejected_by_l0,
            l1_channel_counts=l1_counts,
            l2_primary_ids=l2_primary_ids,
            l2_dropped=l2_dropped,
            l3_dropped=plan.dropped_reasons,
            delivered_spans=(),
            commit_ok=False,
            commit_reject_reason=f"hard_budget_exceeded:{tok}>{view.profile.total_budget}",
            elapsed_ms=elapsed_ms,
        )
        return RenderReceipt(
            text="",
            final_tokens=0,
            plan=plan,
            trace=trace,
            commit_ok=False,
            commit_reject_reason=trace.commit_reject_reason,
        )

    trace = StageTrace(
        request_id=view.request_id,
        profile_name=view.profile.name,
        l0_admitted=len(view.records),
        l0_rejected=view.rejected_by_l0,
        l1_channel_counts=l1_counts,
        l2_primary_ids=l2_primary_ids,
        l2_dropped=l2_dropped,
        l3_dropped=plan.dropped_reasons,
        delivered_spans=spans,
        commit_ok=True,
        commit_reject_reason=None,
        elapsed_ms=elapsed_ms,
    )
    return RenderReceipt(
        text=text,
        final_tokens=tok,
        plan=plan,
        trace=trace,
        commit_ok=True,
        commit_reject_reason=None,
    )
