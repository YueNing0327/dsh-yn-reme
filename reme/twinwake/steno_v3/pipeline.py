"""Steno v3 End-to-End Pipeline Orchestrator (L0 -> L1 -> L2 -> L3 -> L4).

Zero monkey-patching, zero global mutable state, zero LLMSelector calls.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import math
import os
from time import perf_counter
from typing import Any, Iterable, Mapping, Sequence
from uuid import uuid4

from .contracts import (
    AuthorizedView,
    BudgetLedger,
    EvidenceItem,
    LiveAuthChecker,
    PackingPlan,
    PipelineProfile,
    RenderReceipt,
    StageTrace,
)
from .due_runtime import DueRequest
from .five4_engine import build_links_and_status
from .l0_auth import build_authorized_view
from .l1_channels import (
    _bm25f_scores,
    build_dialogue_channel,
    build_verbatim_channel,
    cosine_sim,
    should_trigger_broad_channel,
)
from .l2_adjudicator import adjudicate
from .l3_arbiter import CompressionObservation, Pruner, arbitrate_and_pack
from .l4_renderer import commit_and_render
from .temporal_broad import build_enhanced_broad_channel, build_enhanced_event_channel


def _merge_tuples(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    if not b:
        return a
    if not a:
        return b
    out = list(a)
    seen = set(a)
    for x in b:
        if x not in seen:
            out.append(x)
            seen.add(x)
    return tuple(out)


def _merge_evidence_item(existing: EvidenceItem, incoming: EvidenceItem) -> EvidenceItem:
    winner, other = (incoming, existing) if incoming.score > existing.score else (existing, incoming)
    merged_meta = dict(other.metadata)
    merged_meta.update(winner.metadata)
    if existing.metadata.get("temporal_mode") or incoming.metadata.get("temporal_mode"):
        merged_meta["temporal_mode"] = True
    return replace(
        winner,
        score=max(existing.score, incoming.score),
        entity_keys=_merge_tuples(winner.entity_keys, other.entity_keys),
        supersedes_ids=_merge_tuples(winner.supersedes_ids, other.supersedes_ids),
        anchor_ids=_merge_tuples(winner.anchor_ids, other.anchor_ids),
        date_clue_text=winner.date_clue_text or other.date_clue_text,
        date_clue_sources=_merge_tuples(winner.date_clue_sources, other.date_clue_sources),
        metadata=merged_meta,
    )


def _merge_channel_items(
    item_lists: Sequence[Sequence[EvidenceItem]],
    *,
    sort_by_score: bool = True,
) -> list[EvidenceItem]:
    merged: dict[str, EvidenceItem] = {}
    for items in item_lists:
        for it in items:
            key = it.item_id
            if key in merged:
                merged[key] = _merge_evidence_item(merged[key], it)
            else:
                merged[key] = it
    out = list(merged.values())
    if sort_by_score:
        out.sort(key=lambda it: (-it.score, it.turn if it.turn is not None else 0, it.item_id))
    return out


def _fuse_dialogue_channels(
    per_query_dialogue: Sequence[tuple[Sequence[EvidenceItem], Mapping[str, float] | None]],
    *,
    max_primary: int,
    primary_weight: float = 1.0,
    primary_top_k_floor: int = 0,
) -> tuple[list[EvidenceItem], dict[str, float] | None]:
    """Merge multi-query L1 dialogue pools with scale-invariant RRF + optional primary anchoring.

    Supports all 7-Arm factorial modes:
    - Equal RRF (Standard / Arm 00 / Arm 01): primary_weight=1.0, primary_top_k_floor=0
    - Asymmetric Primary Anchoring (Arm 10 / Arm 11): primary_weight=2.0, primary_top_k_floor=6
    - Weighted RRF without seat locking (Arm 20): primary_weight=1.5, primary_top_k_floor=0
    """
    eff_primary_weight = (
        float(primary_weight)
        if isinstance(primary_weight, (int, float))
        and not isinstance(primary_weight, bool)
        and math.isfinite(float(primary_weight))
        and float(primary_weight) > 0.0
        else 1.0
    )
    eff_primary_floor = max(0, int(primary_top_k_floor)) if not isinstance(primary_top_k_floor, bool) else 0

    merged_by_key: dict[str, EvidenceItem] = {}
    rank_entries: dict[str, list[tuple[int, int, float]]] = {}  # (q_idx, rank, norm_s)
    has_any_ext = False
    active_queries_with_signal = 0

    for q_idx, (d_items, eff_ext) in enumerate(per_query_dialogue):
        if eff_ext:
            has_any_ext = True
        local_best: dict[str, tuple[float, EvidenceItem]] = {}
        floor_ext = (min(eff_ext.values()) - 10.0) if eff_ext else 0.0
        for it in d_items:
            key = it.span.root_id or it.item_id
            if key in merged_by_key:
                merged_by_key[key] = _merge_evidence_item(merged_by_key[key], it)
            else:
                merged_by_key[key] = it

            has_signal = (bool(eff_ext) and it.item_id in eff_ext) or it.score > 0.0
            if not has_signal:
                continue
            if eff_ext:
                raw_s = float(eff_ext[it.item_id]) if it.item_id in eff_ext else float(floor_ext + it.score * 1e-3)
            else:
                raw_s = float(it.score)
            prev = local_best.get(key)
            if prev is None or raw_s > prev[0]:
                local_best[key] = (raw_s, it)

        if not local_best:
            continue
        active_queries_with_signal += 1
        ordered = sorted(
            local_best.items(),
            key=lambda kv: (-kv[1][0], kv[1][1].turn if kv[1][1].turn is not None else 0, kv[1][1].item_id),
        )
        s_max = ordered[0][1][0]
        s_min = ordered[-1][1][0]
        span = s_max - s_min
        for rank, (key, (raw_s, _)) in enumerate(ordered):
            norm_s = ((raw_s - s_min) / span) if span > 1e-12 else 1.0
            rank_entries.setdefault(key, []).append((q_idx, rank, norm_s))

    quota_per_query = max(1, min(3, max_primary // max(1, active_queries_with_signal)))
    fused_items: list[EvidenceItem] = []
    for key, it in merged_by_key.items():
        entries = rank_entries.get(key)
        if entries:
            rrf = sum(
                (eff_primary_weight if qi == 0 else 1.0) / (60.0 + r + 1.0)
                for qi, r, _ in entries
            )
            max_norm = max(ns for _, _, ns in entries)
            q0_ranks = [r for qi, r, _ in entries if qi == 0]
            if eff_primary_floor > 0 and q0_ranks and min(q0_ranks) < eff_primary_floor:
                # Protected Top-K primary anchor seats: strictly above any non-anchored item
                anchor_bonus = 0.20 + 0.05 / (1.0 + min(q0_ranks))
                fused_score = anchor_bonus + rrf + 0.002 * max_norm
            else:
                best_rank = min(r for _, r, _ in entries)
                quota_bonus = (0.05 / (1.0 + best_rank)) if best_rank < quota_per_query else 0.0
                fused_score = quota_bonus + rrf + 0.002 * max_norm
        else:
            fused_score = 0.0
        fused_items.append(replace(it, score=fused_score))

    fused_items.sort(key=lambda it: (-it.score, it.turn if it.turn is not None else 0, it.item_id))
    if has_any_ext:
        merged_ext = {it.item_id: it.score for it in fused_items if it.score > 0.0}
        return fused_items, (merged_ext or None)
    return fused_items, None


def _empty_render_receipt(
    *,
    request_id: str,
    profile: PipelineProfile,
    l0_admitted: int = 0,
    l0_rejected: Mapping[str, str] | None = None,
    elapsed_ms: float = 0.0,
) -> RenderReceipt:
    ledger = BudgetLedger(
        total_budget=profile.total_budget,
        p0_tokens=0,
        p1_tokens=0,
        p2_floor_requested=0,
        p2_tokens_used=0,
        p2_floor_returned=0,
        p3_refill_tokens=0,
        final_tokens=0,
        dry_run_calls=0,
        reclaimed_items=0,
        eviction_refill_recovered=0,
        compressed_items=0,
        saved_by_compression=0,
        dedup_skipped=0,
    )
    plan = PackingPlan(
        p1_primary=(),
        p1_anchored=(),
        p2_verbatim=(),
        p2_date_clues=(),
        p2_events=(),
        p2_broad=(),
        p3_neighbors=(),
        p3_recent=(),
        text_overrides={},
        dropped_reasons={},
        ledger=ledger,
    )
    trace = StageTrace(
        request_id=request_id,
        profile_name=profile.name,
        l0_admitted=l0_admitted,
        l0_rejected=dict(l0_rejected or {}),
        l1_channel_counts={},
        l2_primary_ids=(),
        l2_dropped={},
        l3_dropped={},
        delivered_spans=(),
        commit_ok=True,
        commit_reject_reason=None,
        elapsed_ms=elapsed_ms,
    )
    return RenderReceipt(
        text="",
        final_tokens=0,
        plan=plan,
        trace=trace,
        commit_ok=True,
        commit_reject_reason=None,
    )


class StenoV3Pipeline:
    """Steno v3 memory reader with request-local post-commit refill.

    STENO_BALANCED_REFILL defaults to 1. Set it to 0 to bypass the injected
    pruner, observations, side vectors and refill on the next read.
    External scores are assumed to come from R4 unless the caller supplies
    r4_ids (pass an empty iterable for non-R4 fallback). Optional refill_vectors
    are keyed by record ID and used only for graph edges, never native L2.
    """

    def __init__(
        self,
        profile: PipelineProfile | None = None,
        *,
        due_request: DueRequest | None = None,
        pruner: Pruner | None = None,
    ) -> None:
        self.pruner = pruner
        self.due_request = due_request
        self.profile = profile or PipelineProfile()

    def _finish(
        self,
        view: AuthorizedView,
        t0: float,
        *,
        dialogue_items: Sequence[EvidenceItem],
        verbatim_items: Sequence[EvidenceItem],
        event_items: Sequence[EvidenceItem],
        broad_items: Sequence[EvidenceItem],
        neighbor_items: Sequence[EvidenceItem],
        recent_items: Sequence[EvidenceItem],
        external_rank_scores: Mapping[str, float] | None,
        head_map: Mapping[str, tuple[str, ...]],
        r4_ids: Iterable[str],
        refill_vectors: Mapping[str, Sequence[float]] | None,
    ) -> RenderReceipt:
        """Share one native arbitration and commit for both single and fused queries."""
        enabled = os.getenv("STENO_BALANCED_REFILL", "1").strip().lower() not in {"0", "off", "false", "no"}
        eligible = frozenset(r4_ids).intersection(external_rank_scores or ()) if enabled else frozenset()
        candidates: Sequence[EvidenceItem] = ()
        scores: Mapping[str, float] = {}
        observations: dict[str, CompressionObservation] = {}

        def observe_scores(items: Sequence[EvidenceItem], values: Mapping[str, float]) -> None:
            nonlocal candidates, scores
            candidates, scores = items, values

        def observe_compression(item: EvidenceItem, observation: CompressionObservation) -> None:
            observations[item.item_id] = observation

        l1_counts = {
            "dialogue": len(dialogue_items),
            "verbatim": len(verbatim_items),
            "event": len(event_items),
            "broad": len(broad_items),
            "neighbor": len(neighbor_items),
            "recent": len(recent_items),
        }

        # L2: Single deterministic 0-LLM adjudicator (with Head Resolution)
        adj = adjudicate(
            view,
            dialogue_items=dialogue_items,
            verbatim_items=verbatim_items,
            event_items=event_items,
            broad_items=broad_items,
            neighbor_items=neighbor_items,
            recent_items=recent_items,
            external_rank_scores=external_rank_scores,
            on_scored=observe_scores if eligible else None,
            head_map=head_map,
        )

        # L3: Single 4,500-token Budget Arbiter & Packer
        plan = arbitrate_and_pack(
            view,
            adj,
            pruner=self.pruner if enabled else None,
            observer=observe_compression if enabled else None,
        )

        # L4: Single-pass Renderer + Pre-Commit Live Revocation Gate
        elapsed_ms = (perf_counter() - t0) * 1000.0
        base = commit_and_render(
            view,
            plan,
            l1_counts=l1_counts,
            l2_primary_ids=tuple(it.item_id for it in adj.primary_items),
            l2_dropped=adj.dropped_reasons,
            elapsed_ms=elapsed_ms,
        )
        if not enabled or not base.commit_ok or base.commit_reject_reason or not base.text:
            return base
        if not observations and not (eligible and adj.primary_items):
            return base

        from .balanced_refill import refill
        from .refill_rank import rank_candidates

        ranked = rank_candidates(
            candidates,
            scores,
            adj.primary_items,
            alpha=view.profile.dedup_alpha,
            correction_exempt=view.profile.enable_correction_exempt_dedup,
            query=view.query,
            eligible=eligible,
            vectors=refill_vectors,
            head=view.profile.max_primary,
        )
        return refill(view, base, ranked=ranked, eligible=eligible, observations=observations)

    def run_view(
        self,
        view: AuthorizedView,
        *,
        query_embedding: Sequence[float] | None = None,
        precomputed_vec_scores: Mapping[str, float] | None = None,
        external_rank_scores: Mapping[str, float] | None = None,
        r4_ids: Iterable[str] | None = None,
        refill_vectors: Mapping[str, Sequence[float]] | None = None,
    ) -> RenderReceipt:
        t0 = perf_counter()

        # Shared single-pass lexical + dense + Five4 Links/Status analysis over L0 AuthorizedView
        bm25_scores = _bm25f_scores(view.query, view.records)
        if precomputed_vec_scores is not None:
            vec_scores = [float(precomputed_vec_scores.get(r.record_id, 0.0)) for r in view.records]
        else:
            has_q_emb = query_embedding is not None and len(query_embedding) > 0
            vec_scores = [
                cosine_sim(query_embedding, r.embedding)
                if (has_q_emb and r.embedding is not None and len(r.embedding) > 0)
                else 0.0
                for r in view.records
            ]
        supersedes_map, head_map, status_map = build_links_and_status(view.records)

        # Bind provenance before Due/A1 can promote additional records. An
        # explicit empty iterable denotes native (non-R4) fallback scores.
        if r4_ids is None:
            r4_ids = external_rank_scores or ()
        if self.due_request is not None:
            view, external_rank_scores = self.due_request.apply(view, view.query, external_rank_scores, status_map)

        # L1: Four orthogonal channels consuming only L0 AuthorizedView
        # Track A3: Optional Missing-Only bilingual temporal/sub-event score enhancement
        date_window_note: str | None = None
        eff_ext_scores = external_rank_scores
        if external_rank_scores and view.records:
            from .bilingual_temporal import enhance_external_scores

            rec_dicts = [
                {
                    "id": r.record_id,
                    "timestamp": r.timestamp,
                    "session": r.session_id,
                    "user": r.user_text,
                    "assistant": r.assistant_text,
                    "text": r.raw_text,
                }
                for r in view.records
            ]
            eff_ext_scores, temp_meta = enhance_external_scores(
                query=view.query,
                records=rec_dicts,
                vec_scores=precomputed_vec_scores or {},
                base_ext_scores=external_rank_scores,
                now_dt=view.now,
                top_k=view.profile.max_primary,
            )
            date_window_note = temp_meta.get("date_window_note")

        ext_ids = set(eff_ext_scores.keys()) if eff_ext_scores else None
        dialogue_items, neighbor_items, recent_items, top30_entropy = build_dialogue_channel(
            view,
            query_embedding=query_embedding,
            precomputed_vec_scores=precomputed_vec_scores,
            precomputed_bm25=bm25_scores,
            supersedes_map=supersedes_map,
            status_map=status_map,
            include_record_ids=ext_ids,
        )
        verbatim_items = build_verbatim_channel(
            view,
            precomputed_bm25=bm25_scores,
            supersedes_map=supersedes_map,
            head_map=head_map,
            status_map=status_map,
            invalidated_due_ids=self.due_request.invalidated_ids if self.due_request else frozenset(),
        )
        event_items = build_enhanced_event_channel(
            view,
            bm25_scores=bm25_scores,
            vec_scores=vec_scores,
            status_map=status_map,
            external_rank_scores=eff_ext_scores,
            date_window_note=date_window_note,
        )
        broad_trigger = should_trigger_broad_channel(
            view.query,
            top30_session_entropy=top30_entropy,
            num_records=len(view.records),
            num_sessions=len({r.session_id for r in view.records if r.session_id}),
        )
        broad_items = build_enhanced_broad_channel(
            view,
            bm25_scores=bm25_scores,
            vec_scores=vec_scores,
            top30_session_entropy=top30_entropy,
            should_trigger=broad_trigger,
        )

        return self._finish(
            view,
            t0,
            dialogue_items=dialogue_items,
            verbatim_items=verbatim_items,
            event_items=event_items,
            broad_items=broad_items,
            neighbor_items=neighbor_items,
            recent_items=recent_items,
            external_rank_scores=eff_ext_scores,
            head_map=head_map,
            r4_ids=r4_ids,
            refill_vectors=refill_vectors,
        )

    def run(
        self,
        *,
        query: str,
        raw_records: Sequence[Mapping[str, Any]],
        now: datetime | str | None = None,
        cutoff_turn: int | None = None,
        domain: str = "default",
        auth_version: str = "v1",
        allowed_paths: Iterable[str] | None = None,
        revoked_ids: Iterable[str] | None = None,
        scoped_filter_active: bool = False,
        live_auth_checker: LiveAuthChecker | None = None,
        query_embedding: Sequence[float] | None = None,
        precomputed_vec_scores: Mapping[str, float] | None = None,
        external_rank_scores: Mapping[str, float] | None = None,
        r4_ids: Iterable[str] | None = None,
        refill_vectors: Mapping[str, Sequence[float]] | None = None,
        request_id: str | None = None,
    ) -> RenderReceipt:
        view = build_authorized_view(
            query=query,
            raw_records=raw_records,
            now=now,
            cutoff_turn=cutoff_turn,
            domain=domain,
            auth_version=auth_version,
            allowed_paths=allowed_paths,
            revoked_ids=revoked_ids,
            profile=self.profile,
            scoped_filter_active=scoped_filter_active,
            live_auth_checker=live_auth_checker,
            request_id=request_id,
        )
        return self.run_view(
            view,
            query_embedding=query_embedding,
            precomputed_vec_scores=precomputed_vec_scores,
            external_rank_scores=external_rank_scores,
            r4_ids=r4_ids,
            refill_vectors=refill_vectors,
        )

    def run_multi_query_view(
        self,
        view: AuthorizedView,
        queries: Sequence[str],
        *,
        original_query: str | None = None,
        query_embeddings: Sequence[Sequence[float] | None] | None = None,
        precomputed_vec_scores_list: Sequence[Mapping[str, float] | None] | None = None,
        external_rank_scores_list: Sequence[Mapping[str, float] | None] | None = None,
        r4_ids: Iterable[str] | None = None,
        refill_vectors: Mapping[str, Sequence[float]] | None = None,
    ) -> RenderReceipt:
        t0 = perf_counter()
        active_indices = [i for i, q in enumerate(queries) if isinstance(q, str) and q.strip()]

        # 0 queries -> legal empty RenderReceipt, zero retrieval overhead
        if not active_indices:
            return _empty_render_receipt(
                request_id=view.request_id,
                profile=view.profile,
                l0_admitted=len(view.records),
                l0_rejected=view.rejected_by_l0,
                elapsed_ms=(perf_counter() - t0) * 1000.0,
            )

        # 1 query -> 100% verbatim delegation to run_view() for byte-for-byte parity
        if len(active_indices) == 1:
            idx = active_indices[0]
            q0 = queries[idx]
            sub_view = view if view.query == q0 else replace(view, query=q0)
            emb0 = query_embeddings[idx] if (query_embeddings and idx < len(query_embeddings)) else None
            vec0 = (
                precomputed_vec_scores_list[idx]
                if (precomputed_vec_scores_list and idx < len(precomputed_vec_scores_list))
                else None
            )
            ext0 = (
                external_rank_scores_list[idx]
                if (external_rank_scores_list and idx < len(external_rank_scores_list))
                else None
            )
            return self.run_view(
                sub_view,
                query_embedding=emb0,
                precomputed_vec_scores=vec0,
                external_rank_scores=ext0,
                r4_ids=r4_ids,
                refill_vectors=refill_vectors,
            )

        # >= 2 queries -> share L0 AuthorizedView + Five4 links/status once, run L1 per query, merge before L2
        supersedes_map, head_map, status_map = build_links_and_status(view.records)
        num_sessions = len({r.session_id for r in view.records if r.session_id})
        rec_dicts: list[dict[str, Any]] | None = None

        per_query_dialogue: list[tuple[list[EvidenceItem], Mapping[str, float] | None]] = []
        all_verbatim: list[list[EvidenceItem]] = []
        all_events: list[list[EvidenceItem]] = []
        all_broad: list[list[EvidenceItem]] = []
        all_neighbors: list[list[EvidenceItem]] = []
        all_recent: list[list[EvidenceItem]] = []
        active_queries: list[str] = []

        for idx in active_indices:
            q_i = queries[idx]
            active_queries.append(q_i)
            sub_view = replace(view, query=q_i)
            emb_i = query_embeddings[idx] if (query_embeddings and idx < len(query_embeddings)) else None
            vec_map_i = (
                precomputed_vec_scores_list[idx]
                if (precomputed_vec_scores_list and idx < len(precomputed_vec_scores_list))
                else None
            )
            ext_map_i = (
                external_rank_scores_list[idx]
                if (external_rank_scores_list and idx < len(external_rank_scores_list))
                else None
            )

            if idx == active_indices[0] and self.due_request is not None:
                sub_view, ext_map_i = self.due_request.apply(sub_view, q_i, ext_map_i, status_map)
            bm25_i = _bm25f_scores(q_i, view.records)
            if vec_map_i is not None:
                vec_i = [float(vec_map_i.get(r.record_id, 0.0)) for r in view.records]
            else:
                has_emb_i = emb_i is not None and len(emb_i) > 0
                vec_i = [
                    cosine_sim(emb_i, r.embedding)
                    if (has_emb_i and r.embedding is not None and len(r.embedding) > 0)
                    else 0.0
                    for r in view.records
                ]

            date_window_note_i: str | None = None
            eff_ext_i = ext_map_i
            if ext_map_i and view.records:
                from .bilingual_temporal import enhance_external_scores

                if rec_dicts is None:
                    rec_dicts = [
                        {
                            "id": r.record_id,
                            "timestamp": r.timestamp,
                            "session": r.session_id,
                            "user": r.user_text,
                            "assistant": r.assistant_text,
                            "text": r.raw_text,
                        }
                        for r in view.records
                    ]
                eff_ext_i, temp_meta = enhance_external_scores(
                    query=q_i,
                    records=rec_dicts,
                    vec_scores=vec_map_i or {},
                    base_ext_scores=ext_map_i,
                    now_dt=view.now,
                    top_k=view.profile.max_primary,
                )
                date_window_note_i = temp_meta.get("date_window_note")

            ext_ids_i = set(eff_ext_i.keys()) if eff_ext_i else None
            d_i, n_i, r_i, ent_i = build_dialogue_channel(
                sub_view,
                query_embedding=emb_i,
                precomputed_vec_scores=vec_map_i,
                precomputed_bm25=bm25_i,
                supersedes_map=supersedes_map,
                status_map=status_map,
                include_record_ids=ext_ids_i,
            )
            v_i = build_verbatim_channel(
                sub_view,
                precomputed_bm25=bm25_i,
                supersedes_map=supersedes_map,
                head_map=head_map,
                status_map=status_map,
                # The boost belongs to q0, but all queries share the same visible cancellations.
                invalidated_due_ids=self.due_request.invalidated_ids if self.due_request else frozenset(),
            )
            e_i = build_enhanced_event_channel(
                sub_view,
                bm25_scores=bm25_i,
                vec_scores=vec_i,
                status_map=status_map,
                external_rank_scores=eff_ext_i,
                date_window_note=date_window_note_i,
            )
            broad_trigger_i = should_trigger_broad_channel(
                q_i,
                top30_session_entropy=ent_i,
                num_records=len(view.records),
                num_sessions=num_sessions,
            )
            b_i = build_enhanced_broad_channel(
                sub_view,
                bm25_scores=bm25_i,
                vec_scores=vec_i,
                top30_session_entropy=ent_i,
                should_trigger=broad_trigger_i,
            )

            per_query_dialogue.append((d_i, eff_ext_i))
            all_verbatim.append(v_i)
            all_events.append(e_i)
            all_broad.append(b_i)
            all_neighbors.append(n_i)
            all_recent.append(r_i)

        # Post-L1, Pre-L2 candidate pool merge (dedup + scale-invariant fair rank fusion)
        dialogue_items, merged_ext_scores = _fuse_dialogue_channels(
            per_query_dialogue,
            max_primary=view.profile.max_primary,
            primary_weight=view.profile.multi_query_primary_weight,
            primary_top_k_floor=view.profile.multi_query_primary_top_k_floor,
        )
        verbatim_items = _merge_channel_items(all_verbatim, sort_by_score=True)
        event_items = _merge_channel_items(all_events, sort_by_score=False)
        broad_items = _merge_channel_items(all_broad, sort_by_score=False)
        neighbor_items = _merge_channel_items(all_neighbors, sort_by_score=True)
        recent_items = _merge_channel_items(all_recent, sort_by_score=True)

        merged_query = (
            original_query.strip()
            if (original_query and original_query.strip())
            else " ; ".join(active_queries)
        )
        merged_view = view if view.query == merged_query else replace(view, query=merged_query)

        if r4_ids is None:
            raw_scores = external_rank_scores_list or ()
            r4_ids = (key for i in active_indices if i < len(raw_scores) for key in (raw_scores[i] or ()))
        return self._finish(
            merged_view,
            t0,
            dialogue_items=dialogue_items,
            verbatim_items=verbatim_items,
            event_items=event_items,
            broad_items=broad_items,
            neighbor_items=neighbor_items,
            recent_items=recent_items,
            external_rank_scores=merged_ext_scores,
            head_map=head_map,
            r4_ids=r4_ids,
            refill_vectors=refill_vectors,
        )

    def run_multi_query(
        self,
        *,
        queries: Sequence[str],
        raw_records: Sequence[Mapping[str, Any]],
        original_query: str | None = None,
        now: datetime | str | None = None,
        cutoff_turn: int | None = None,
        domain: str = "default",
        auth_version: str = "v1",
        allowed_paths: Iterable[str] | None = None,
        revoked_ids: Iterable[str] | None = None,
        scoped_filter_active: bool = False,
        live_auth_checker: LiveAuthChecker | None = None,
        query_embeddings: Sequence[Sequence[float] | None] | None = None,
        precomputed_vec_scores_list: Sequence[Mapping[str, float] | None] | None = None,
        external_rank_scores_list: Sequence[Mapping[str, float] | None] | None = None,
        r4_ids: Iterable[str] | None = None,
        refill_vectors: Mapping[str, Sequence[float]] | None = None,
        request_id: str | None = None,
    ) -> RenderReceipt:
        t0 = perf_counter()
        active_indices = [i for i, q in enumerate(queries) if isinstance(q, str) and q.strip()]
        if not active_indices:
            return _empty_render_receipt(
                request_id=request_id or f"req_{uuid4().hex[:12]}",
                profile=self.profile,
                elapsed_ms=(perf_counter() - t0) * 1000.0,
            )

        if len(active_indices) == 1:
            idx = active_indices[0]
            q0 = queries[idx]
            view = build_authorized_view(
                query=q0,
                raw_records=raw_records,
                now=now,
                cutoff_turn=cutoff_turn,
                domain=domain,
                auth_version=auth_version,
                allowed_paths=allowed_paths,
                revoked_ids=revoked_ids,
                profile=self.profile,
                scoped_filter_active=scoped_filter_active,
                live_auth_checker=live_auth_checker,
                request_id=request_id,
            )
            emb0 = query_embeddings[idx] if (query_embeddings and idx < len(query_embeddings)) else None
            vec0 = (
                precomputed_vec_scores_list[idx]
                if (precomputed_vec_scores_list and idx < len(precomputed_vec_scores_list))
                else None
            )
            ext0 = (
                external_rank_scores_list[idx]
                if (external_rank_scores_list and idx < len(external_rank_scores_list))
                else None
            )
            return self.run_view(
                view,
                query_embedding=emb0,
                precomputed_vec_scores=vec0,
                external_rank_scores=ext0,
                r4_ids=r4_ids,
                refill_vectors=refill_vectors,
            )

        active_queries = [queries[i] for i in active_indices]
        merged_query = (
            original_query.strip()
            if (original_query and original_query.strip())
            else " ; ".join(active_queries)
        )
        view = build_authorized_view(
            query=merged_query,
            raw_records=raw_records,
            now=now,
            cutoff_turn=cutoff_turn,
            domain=domain,
            auth_version=auth_version,
            allowed_paths=allowed_paths,
            revoked_ids=revoked_ids,
            profile=self.profile,
            scoped_filter_active=scoped_filter_active,
            live_auth_checker=live_auth_checker,
            request_id=request_id,
        )
        return self.run_multi_query_view(
            view,
            queries,
            original_query=original_query,
            query_embeddings=query_embeddings,
            precomputed_vec_scores_list=precomputed_vec_scores_list,
            external_rank_scores_list=external_rank_scores_list,
            r4_ids=r4_ids,
            refill_vectors=refill_vectors,
        )


def run_steno_v3(**kwargs: Any) -> RenderReceipt:
    """Convenience one-shot entry point for Steno v3."""
    profile = kwargs.pop("profile", None)
    return StenoV3Pipeline(profile=profile).run(**kwargs)


def run_steno_v3_multi(**kwargs: Any) -> RenderReceipt:
    """Convenience one-shot multi-query entry point for Steno v3."""
    profile = kwargs.pop("profile", None)
    return StenoV3Pipeline(profile=profile).run_multi_query(**kwargs)
