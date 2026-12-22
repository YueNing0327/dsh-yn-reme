#!/usr/bin/env python3
"""Single-Source-of-Truth Configuration for `nextgen_v11_baseline`.

Strictly implements the three-tier freeze policy (Milestone 4 §4 & Milestone 5 §8):
  - Default-ON Green-Frozen (8 flags): all `True`
  - Default-OFF Experimental (4 flags): all `False` (opt-in, full source & tests included)
  - Locked-Disabled (3 flags): hard-locked `False` (enabling raises `ValueError`)

No module in `nextgen_v11_baseline/src/` is permitted to override these defaults
with hardcoded `True` values (closes M5-P1-08).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any, Dict, Tuple

BASELINE_VERSION = "nextgen-v11-research-baseline-v1.0"
DEFAULT_BUDGET_TOKENS = 4500

DEFAULT_ON_FLAGS: Tuple[str, ...] = (
    "enable_rb10_bpg",
    "enable_dynamic_knapsack_v2",
    "enable_gatekeeper_5kb_body_only",
    "enable_wait_terminal_isolation",
    "enable_actionable_clock_filter",
    "enable_strict_zero_regression_gate",
    "enable_judge_receipt_recompute_audit",
    "enable_dynamic_non_terminal_audit",
)

DEFAULT_OFF_EXPERIMENTAL_FLAGS: Tuple[str, ...] = (
    "enable_eo_frames",
    "enable_state_v231",
    "enable_trigger_vba_gate",
    "enable_trigger_cir",
)

LOCKED_DISABLED_FLAGS: Tuple[str, ...] = (
    "enable_sum_frames",
    "enable_resident_active_ledger",
    "enable_prior_based_extraction",
)

ALL_BOOLEAN_FLAGS: Tuple[str, ...] = (
    DEFAULT_ON_FLAGS + DEFAULT_OFF_EXPERIMENTAL_FLAGS + LOCKED_DISABLED_FLAGS
)


@dataclass(frozen=True)
class NextGenV11BaselineConfig:
    """Immutable single-source-of-truth baseline configuration."""

    baseline_version: str = BASELINE_VERSION
    budget_tokens: int = DEFAULT_BUDGET_TOKENS

    # 🟢 Default-ON Green-Frozen Components (8)
    enable_rb10_bpg: bool = True
    enable_dynamic_knapsack_v2: bool = True
    enable_gatekeeper_5kb_body_only: bool = True
    enable_wait_terminal_isolation: bool = True
    enable_actionable_clock_filter: bool = True
    enable_strict_zero_regression_gate: bool = True
    enable_judge_receipt_recompute_audit: bool = True
    enable_dynamic_non_terminal_audit: bool = True

    # 🟡 Default-OFF Experimental Flag Components (4)
    enable_eo_frames: bool = False
    enable_state_v231: bool = False
    enable_trigger_vba_gate: bool = False
    enable_trigger_cir: bool = False

    # 🔴 Explicitly Locked-Disabled Components (3)
    enable_sum_frames: bool = False
    enable_resident_active_ledger: bool = False
    enable_prior_based_extraction: bool = False

    def __post_init__(self) -> None:
        if type(self.baseline_version) is not str:
            raise TypeError(
                f"baseline_version must be str, got {type(self.baseline_version).__name__}"
            )
        if not self.baseline_version.strip():
            raise ValueError("baseline_version must be a non-empty string")

        for flag in ALL_BOOLEAN_FLAGS:
            val = getattr(self, flag)
            if type(val) is not bool:
                raise TypeError(
                    f"Flag `{flag}` must be a strict bool, got {type(val).__name__} ({val!r})"
                )

        for flag in LOCKED_DISABLED_FLAGS:
            if getattr(self, flag) is not False:
                raise ValueError(
                    f"Flag `{flag}` is explicitly locked to False in {BASELINE_VERSION} "
                    f"and cannot be enabled."
                )

        if type(self.budget_tokens) is not int:
            raise TypeError(
                f"budget_tokens must be a strict int, got {type(self.budget_tokens).__name__} ({self.budget_tokens!r})"
            )
        if self.budget_tokens <= 0:
            raise ValueError("budget_tokens must be a positive integer")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def config_fingerprint(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=True).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


# Single canonical default configuration instance across the entire package
DEFAULT_CONFIG = NextGenV11BaselineConfig()
