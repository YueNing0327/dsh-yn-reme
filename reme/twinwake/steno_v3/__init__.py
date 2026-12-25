"""Steno v3 — Zero-LLM, Non-Conflicting, Single-Arbiter Memory Read Architecture.

Core principles:
1. L0 AuthorizedView is the single source of truth for auth, revocation, time cutoff, and session IDs.
2. L1 runs 4 orthogonal evidence channels (DialoguePair, Verbatim/Five4, Event/MemCell, Broad/MapReduce)
   without fighting over a shared 72-slot LLM window.
3. L2 is the single deterministic 0-LLM adjudicator (position-unbiased ranking + correction-exempt dedup).
4. L3 is the single 4,500-token Budget Arbiter using Renderer.dry_run as exact Cost Oracle,
   with 4-tier elastic borrow/return, RB-10.1/V11 single-pass compression proposals, 3-layer dedup,
   and post-eviction small-item refill.
5. L4 performs late single-pass rendering + pre-commit live revocation re-check + span-level StageTrace.
"""
from __future__ import annotations

from .contracts import (
    DEFAULT_SUPPLEMENT_FLOOR,
    TOTAL_BUDGET,
    AdjudicationPlan,
    AuthorizedView,
    BudgetLedger,
    ChannelKind,
    EvidenceItem,
    PackingPlan,
    PipelineProfile,
    RenderReceipt,
    SpanRef,
    StageTrace,
)
from .pipeline import StenoV3Pipeline, run_steno_v3, run_steno_v3_multi
from .reme_adapter import (
    ENV_STENO_V3,
    ENV_STENO_V3_PRIMARY_TOP_K_FLOOR,
    ENV_STENO_V3_PRIMARY_WEIGHT,
    ENV_STENO_V3_R4,
    describe_fusion_strategy,
    evidence_map_to_records,
    is_steno_v3_enabled,
    is_steno_v3_r4_enabled,
    resolve_steno_v3_fusion_params,
    run_reme_multi_with_steno_v3,
    run_reme_with_steno_v3,
    score_evidence_with_r4,
)

__all__ = [
    "TOTAL_BUDGET",
    "DEFAULT_SUPPLEMENT_FLOOR",
    "ENV_STENO_V3",
    "ENV_STENO_V3_R4",
    "ENV_STENO_V3_PRIMARY_WEIGHT",
    "ENV_STENO_V3_PRIMARY_TOP_K_FLOOR",
    "ChannelKind",
    "SpanRef",
    "EvidenceItem",
    "PipelineProfile",
    "AuthorizedView",
    "AdjudicationPlan",
    "BudgetLedger",
    "PackingPlan",
    "StageTrace",
    "RenderReceipt",
    "StenoV3Pipeline",
    "run_steno_v3",
    "run_steno_v3_multi",
    "is_steno_v3_enabled",
    "is_steno_v3_r4_enabled",
    "resolve_steno_v3_fusion_params",
    "describe_fusion_strategy",
    "score_evidence_with_r4",
    "evidence_map_to_records",
    "run_reme_with_steno_v3",
    "run_reme_multi_with_steno_v3",
]
