"""Ultimate_Clean_v1: Clean Base + Bundle-First + Cost-Aware 12-Slot Allocation + RAAP-v1.

Public, self-contained module package for ReMe TwinWake and desktop reader integration.
Zero private data, zero domain-specific dirty wordlists, zero fine-tuned magic numbers.
"""
from __future__ import annotations

from .bundle_first import (
    BundleRouteDecision,
    route_bundle_first,
    run_ultimate_clean_v1,
)
from .cost_aware_stages import (
    DEFAULT_BUDGET,
    DEFAULT_LIMIT,
    DEFAULT_ROLE_LABELS,
    allocate_cost_aware,
    apply_zero_regression_guard,
    estimate_role_costs,
    exact_role_cost,
    stages_allocate,
)
from .raap_v1 import (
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

VERSION = "ultimate-clean-v1"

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
