"""Steno Memory System — NextGen V11 Green-Frozen Components (`nextgen_v11`).

Tiered architecture (0 external ML deps, 0 query-time LLM calls, pure Python stdlib):
  - Default-ON Green-Frozen (8 components)
  - Default-OFF Experimental Flags (4 components, full source & unit tests included)
  - Locked-Disabled (3 components, hard-locked to False)
"""

from .config import (
    BASELINE_VERSION,
    DEFAULT_CONFIG,
    DEFAULT_OFF_EXPERIMENTAL_FLAGS,
    DEFAULT_ON_FLAGS,
    LOCKED_DISABLED_FLAGS,
    NextGenV11BaselineConfig,
)
from .dynamic_knapsack_allocator_v2 import (
    DynamicBudgetConfigV2,
    SlotCandidate,
    allocate_assistant_knapsack_v2,
    enforce_hard_assistant_reserve,
)
from .pipeline_facade import FACADE_VERSION, NextGenV11BaselinePipeline
from .pressure_gate import PressureGateDecision, should_enable_knapsack_v2

__all__ = [
    "BASELINE_VERSION",
    "DEFAULT_CONFIG",
    "DEFAULT_OFF_EXPERIMENTAL_FLAGS",
    "DEFAULT_ON_FLAGS",
    "DynamicBudgetConfigV2",
    "FACADE_VERSION",
    "LOCKED_DISABLED_FLAGS",
    "NextGenV11BaselineConfig",
    "NextGenV11BaselinePipeline",
    "PressureGateDecision",
    "SlotCandidate",
    "allocate_assistant_knapsack_v2",
    "enforce_hard_assistant_reserve",
    "should_enable_knapsack_v2",
]
