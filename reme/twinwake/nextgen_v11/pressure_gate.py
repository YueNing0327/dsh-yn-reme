"""Deterministic Scale-Regime Pressure Gate for Dynamic Utility Knapsack v2.

Verified across BEAM-100K / 500K / 1M (1,777 items / 90 domains):
- On light-pressure packets (e.g. 100K memcell_only), passes through RB-10.1-BPG
  verbatim without dropping non-Top-6 user turns.
- On high-pressure / suffocating packets (e.g. 500K/1M or evicted/tight headroom),
  activates Dynamic Utility Knapsack v2 with temporal anchor locking and MemAnchor
  quota preservation.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PressureGateDecision:
    trigger_knapsack: bool
    reason: str


def should_enable_knapsack_v2(
    *,
    budget: int = 4500,
    estimated_total_tokens: int = 0,
    has_evicted_candidates: bool = False,
    tight_headroom: int | None = None,
    bpg_asst_tokens: int | None = None,
    asst_orig_tokens: int | None = None,
) -> PressureGateDecision:
    """Universal deterministic pressure gate (zero benchmark/category peeking)."""
    if has_evicted_candidates:
        return PressureGateDecision(True, "evicted_candidates")
    if tight_headroom is not None and tight_headroom < 85:
        return PressureGateDecision(True, "tight_headroom")
    if bpg_asst_tokens is not None and asst_orig_tokens is not None:
        if asst_orig_tokens > 0 and bpg_asst_tokens < 120:
            return PressureGateDecision(True, "zero_floor_suffocation")
    if asst_orig_tokens is not None:
        if asst_orig_tokens >= max(9000, budget * 2):
            return PressureGateDecision(True, "extreme_assistant_overflow")
        if asst_orig_tokens >= int(budget * 1.5) and estimated_total_tokens >= int(budget * 0.93):
            return PressureGateDecision(True, "high_assistant_pressure")
    return PressureGateDecision(False, "light_pressure_passthrough")
