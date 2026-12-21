"""rb-v5-audit-clean: Audit-Clean Memory Synergy Baseline for ReMe TwinWake.

Public, self-contained module package for ReMe TwinWake and desktop five-space
reader integration. Features:
- P0 full-source closure & target revocation cascade (`tef_indexkeys`)
- Bilingual query-guided K=3 Map-Reduce summarization with strict closure & 0 unknown dates (`mapreduce_sum_engine`)
- Partial-revocation safe MemScene rebuilding (`memscene_clean_engine`)
- Explicit-now dual-clock state evaluation & fail-closed reminder tracking (`dual_clock_state`, `reminder_track`)
- Generic acronym-preserving budget router & monotonic macro-light deduplication (`budget_router`, `macro_light_dedup`)
- Clean Base + Bundle-First + Cost-Aware 12-Slot Allocation + RAAP-v1 (`clean_base`, `bundle_first`, `cost_aware_stages`, `raap_v1`)

Zero private data, zero evaluation metadata reads, zero hardcoded personas,
zero domain-specific dirty wordlists, and zero thousandth magic numbers.
"""
from __future__ import annotations

from .modules import (
    budget_router,
    bundle_first,
    cost_aware_stages,
    dual_clock_state,
    macro_evidence,
    macro_light_dedup,
    mapreduce_sum_engine,
    memscene_clean_engine,
    raap_v1,
    reminder_track,
    tef_indexkeys,
)
from .modules.bundle_first import (
    BundleRouteDecision,
    route_bundle_first,
    run_ultimate_clean_v1,
)
from .modules.cost_aware_stages import (
    DEFAULT_BUDGET,
    DEFAULT_LIMIT,
    DEFAULT_ROLE_LABELS,
    allocate_cost_aware,
    apply_zero_regression_guard,
    estimate_role_costs,
    exact_role_cost,
    stages_allocate,
)
from .modules.raap_v1 import (
    ELLIPSIS_MARKER,
    SHORT_ASSISTANT_LIMIT,
    TOKEN_LIMIT,
    PruneResult,
    SentenceSpan,
    default_count_tokens,
    format_b_memory,
    is_short_user_reply,
    is_temporal_anchor_sentence,
    pack_raap_v1,
    prune_assistant_text,
    split_sentences,
    verify_full_packet,
    verify_pruned_assistant,
)

VERSION = "rb-v5-audit-clean"

__all__ = [
    "VERSION",
    "TOKEN_LIMIT",
    "SHORT_ASSISTANT_LIMIT",
    "ELLIPSIS_MARKER",
    "DEFAULT_LIMIT",
    "DEFAULT_BUDGET",
    "DEFAULT_ROLE_LABELS",
    "SentenceSpan",
    "PruneResult",
    "BundleRouteDecision",
    "budget_router",
    "bundle_first",
    "cost_aware_stages",
    "dual_clock_state",
    "macro_evidence",
    "macro_light_dedup",
    "mapreduce_sum_engine",
    "memscene_clean_engine",
    "raap_v1",
    "reminder_track",
    "tef_indexkeys",
    "default_count_tokens",
    "split_sentences",
    "is_short_user_reply",
    "is_temporal_anchor_sentence",
    "prune_assistant_text",
    "verify_pruned_assistant",
    "verify_full_packet",
    "format_b_memory",
    "pack_raap_v1",
    "stages_allocate",
    "estimate_role_costs",
    "exact_role_cost",
    "allocate_cost_aware",
    "apply_zero_regression_guard",
    "route_bundle_first",
    "run_ultimate_clean_v1",
]
