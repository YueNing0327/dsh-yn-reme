"""Steno v3 End-to-End Pipeline Orchestrator (L0 -> L1 -> L2 -> L3 -> L4).

Zero monkey-patching, zero global mutable state, zero LLMSelector calls.
"""
from __future__ import annotations

from datetime import datetime
from time import perf_counter
from typing import Any, Iterable, Mapping, Sequence

from .contracts import (
    AuthorizedView,
    LiveAuthChecker,
    PipelineProfile,
    RenderReceipt,
)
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
from .l3_arbiter import arbitrate_and_pack
from .l4_renderer import commit_and_render
from .temporal_broad import build_enhanced_broad_channel, build_enhanced_event_channel


class StenoV3Pipeline:
    """Stateless, thread-safe Steno v3 memory read pipeline."""

    def __init__(self, profile: PipelineProfile | None = None) -> None:
        self.profile = profile or PipelineProfile()

    def run_view(
        self,
        view: AuthorizedView,
        *,
        query_embedding: Sequence[float] | None = None,
        precomputed_vec_scores: Mapping[str, float] | None = None,
        external_rank_scores: Mapping[str, float] | None = None,
    ) -> RenderReceipt:
        t0 = perf_counter()

        # Shared single-pass lexical + dense + Five4 Links/Status analysis over L0 AuthorizedView
        bm25_scores = _bm25f_scores(view.query, view.records)
        if precomputed_vec_scores is not None:
            vec_scores = [float(precomputed_vec_scores.get(r.record_id, 0.0)) for r in view.records]
        else:
            vec_scores = [
                cosine_sim(query_embedding, r.embedding) if (query_embedding and r.embedding) else 0.0
                for r in view.records
            ]
        supersedes_map, head_map, status_map = build_links_and_status(view.records)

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
            external_rank_scores=eff_ext_scores,
            head_map=head_map,
        )

        # L3: Single 4,500-token Budget Arbiter & Packer
        plan = arbitrate_and_pack(view, adj)

        # L4: Single-pass Renderer + Pre-Commit Live Revocation Gate
        elapsed_ms = (perf_counter() - t0) * 1000.0
        return commit_and_render(
            view,
            plan,
            l1_counts=l1_counts,
            l2_primary_ids=tuple(it.item_id for it in adj.primary_items),
            l2_dropped=adj.dropped_reasons,
            elapsed_ms=elapsed_ms,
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
        )


def run_steno_v3(**kwargs: Any) -> RenderReceipt:
    """Convenience one-shot entry point for Steno v3."""
    profile = kwargs.pop("profile", None)
    return StenoV3Pipeline(profile=profile).run(**kwargs)
