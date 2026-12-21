"""Combo 1 (Bundle-First: WidthQuery x StateBundle Complementary Routing) & Ultimate_Clean_v1 Pipeline.

Routing priority (pure deterministic, zero magic numbers, zero private data):
1. StateBundle candidate (when verified & wire-changed) takes precedence over WidthQuery.
2. WidthQuery candidate (when verified & wire-changed and not already handled by StateBundle).
3. Cost-Aware 12-Slot Stage Allocation (Combo 2) with Zero-Regression Guard when neither
   StateBundle nor WidthQuery fired.
4. Clean Base fallback when no upstream expansion applies.
5. Adaptive RAAP-v1 (Role-Aware Asymmetric Assistant Pruning + EN/ZH Temporal Anchor Protection)
   whenever the selected candidate overflows the token budget (<= 4,500 tokens, 0 violations).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .raap_v1 import TOKEN_LIMIT, default_count_tokens, pack_raap_v1


@dataclass(frozen=True)
class BundleRouteDecision:
    route: str
    source_arm: str
    selected_payload: dict[str, Any]
    raap_applied: bool
    raap_status: str
    memory_text: str
    memory_tokens: int
    temporal_anchors_kept: int


def route_bundle_first(
    *,
    clean_base: dict[str, Any],
    statebundle: dict[str, Any] | None = None,
    widthquery: dict[str, Any] | None = None,
    cost_aware_d1: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Select the highest-priority verified candidate in Bundle-First complementary order.

    Each candidate dict (when provided) is expected to carry:
      - `memory_text`: str
      - `memory_tokens`: int
      - `b_same_as_a`: bool (True if candidate overflowed B and fell back to A)
      - `a_source_spans`: dict[(turn_id, role), list[(lo, hi)]]
      - `verified`: bool (optional, defaults True)
      - `changed`: bool (optional, defaults True)
    """
    if statebundle and statebundle.get("verified", True) and statebundle.get("changed", True):
        return "clean_statebundle", statebundle
    if widthquery and widthquery.get("verified", True) and widthquery.get("changed", True):
        return "clean_widthquery", widthquery
    if cost_aware_d1 and cost_aware_d1.get("verified", True) and cost_aware_d1.get("changed", True):
        return "clean_d1", cost_aware_d1
    return "clean_base", clean_base


def run_ultimate_clean_v1(
    *,
    question: str,
    turns_by_id: dict[int, dict[str, Any]],
    contract: str,
    clean_base: dict[str, Any],
    statebundle: dict[str, Any] | None = None,
    widthquery: dict[str, Any] | None = None,
    cost_aware_d1: dict[str, Any] | None = None,
    budget: int = TOKEN_LIMIT,
    count_tokens: Callable[[str], int] = default_count_tokens,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> BundleRouteDecision:
    """Execute the full Ultimate_Clean_v1 routing + adaptive RAAP-v1 rescue pipeline."""
    source_arm, chosen = route_bundle_first(
        clean_base=clean_base,
        statebundle=statebundle,
        widthquery=widthquery,
        cost_aware_d1=cost_aware_d1,
    )

    raap_out = pack_raap_v1(
        orig_memory_text=chosen["memory_text"],
        orig_memory_tokens=chosen["memory_tokens"],
        b_same_as_a=bool(chosen.get("b_same_as_a", False)),
        question=question,
        turns_by_id=turns_by_id,
        a_source_spans=chosen.get("a_source_spans", {}),
        contract=contract,
        budget=budget,
        count_tokens=count_tokens,
        user_label=user_label,
        assistant_label=assistant_label,
    )

    # If cost_aware_d1 overflowed and could not be rescued, gracefully fall back to clean_base + RAAP-v1
    if source_arm == "clean_d1" and bool(chosen.get("b_same_as_a", False)) and not raap_out["rescued"]:
        fb_out = pack_raap_v1(
            orig_memory_text=clean_base["memory_text"],
            orig_memory_tokens=clean_base["memory_tokens"],
            b_same_as_a=bool(clean_base.get("b_same_as_a", False)),
            question=question,
            turns_by_id=turns_by_id,
            a_source_spans=clean_base.get("a_source_spans", {}),
            contract=contract,
            budget=budget,
            count_tokens=count_tokens,
            user_label=user_label,
            assistant_label=assistant_label,
        )
        return BundleRouteDecision(
            route=f"clean_base_fallback+raap_v1_{fb_out['status']}",
            source_arm="clean_base_fallback",
            selected_payload=clean_base,
            raap_applied=bool(fb_out["changed"]),
            raap_status=fb_out["status"],
            memory_text=fb_out["memory_text"],
            memory_tokens=fb_out["memory_tokens"],
            temporal_anchors_kept=int(fb_out.get("temporal_anchors_kept", 0)),
        )

    route_name = (
        f"{source_arm}+raap_v1_{raap_out['status']}"
        if raap_out["changed"]
        else f"{source_arm}_fit_unchanged"
    )
    return BundleRouteDecision(
        route=route_name,
        source_arm=source_arm,
        selected_payload=chosen,
        raap_applied=bool(raap_out["changed"]),
        raap_status=raap_out["status"],
        memory_text=raap_out["memory_text"],
        memory_tokens=raap_out["memory_tokens"],
        temporal_anchors_kept=int(raap_out.get("temporal_anchors_kept", 0)),
    )
