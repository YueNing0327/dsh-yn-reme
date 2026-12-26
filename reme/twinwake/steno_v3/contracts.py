"""Immutable strongly-typed contracts for Steno v3.

Single-writer invariants:
- Only `TOTAL_BUDGET` here defines the 4,500-token hard limit across Steno v3.
- Every intermediate artifact between L0 -> L1 -> L2 -> L3 -> L4 is frozen (read-only).
- No formatted prompt strings are mutated between layers; only L4 Renderer produces final text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Mapping, Sequence

# Single source of truth for the global memory context hard budget.
TOTAL_BUDGET: int = 4500
DEFAULT_SUPPLEMENT_FLOOR: int = 600
MAX_SUPPLEMENT_FLOOR: int = 900
DEFAULT_RB10_PRESSURE_THRESHOLD: int = 3800


class ChannelKind(str, Enum):
    DIALOGUE = "dialogue"      # L1-Ch1: Paired User+Assistant dialogue unit
    VERBATIM = "verbatim"      # L1-Ch2: Five4 authorized user verbatim + date clues
    EVENT = "event"            # L1-Ch3: Out-of-body state/event/instruction evolution (MemCell)
    BROAD = "broad"            # L1-Ch4: Cross-period Early/Mid/Late synthesis facts (MapReduce)
    NEIGHBOR = "neighbor"      # P3 refill: authorized adjacent context
    RECENT = "recent"          # P3 refill: authorized recent turns


@dataclass(frozen=True)
class SpanRef:
    """Exact provenance coordinates bound to an immutable source_version."""

    root_id: str
    path: str
    start_line: int = 0
    end_line: int = 0
    source_version: str = ""
    char_start: int | None = None
    char_end: int | None = None


@dataclass(frozen=True)
class EvidenceItem:
    """Normalized read-only evidence unit flowing from L1 -> L2 -> L3 -> L4."""

    item_id: str
    channel: ChannelKind
    span: SpanRef
    text: str
    user_text: str = ""
    assistant_text: str = ""
    session_id: str | None = None
    turn: int | None = None
    timestamp: str | None = None
    known_at: str | None = None
    score: float = 0.0
    entity_keys: tuple[str, ...] = ()
    supersedes_ids: tuple[str, ...] = ()
    anchor_ids: tuple[str, ...] = ()
    atomic_group_id: str | None = None
    date_clue_text: str = ""
    date_clue_sources: tuple[str, ...] = ()
    embedding: tuple[float, ...] | None = None
    # User verbatim & event/broad facts are never truncated mid-sentence; only long assistant replies may fold.
    allow_assistant_compress: bool = False
    is_daily_index: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PipelineProfile:
    """Single declarative profile replacing scattered boolean flags."""

    name: str = "steno_v3_default"
    total_budget: int = TOTAL_BUDGET
    supplement_floor: int = DEFAULT_SUPPLEMENT_FLOOR
    max_primary: int = 12
    dynamic_primary_k: bool = True
    max_primary_cap: int = 48
    # Channel toggles (all 4 orthogonal channels enabled by default)
    enable_dialogue_pairing: bool = True
    enable_verbatim_channel: bool = True
    enable_event_channel: bool = True
    enable_broad_channel: bool = True
    # L2 adjudication controls (0-LLM deterministic)
    enable_position_unbiased_rank: bool = True
    enable_correction_exempt_dedup: bool = True
    dedup_alpha: float = 0.20
    # Multi-query dialogue fusion controls (7-Arm factorial parameters)
    multi_query_primary_weight: float = 1.0
    multi_query_primary_top_k_floor: int = 0
    # L3 packing controls
    rb10_pressure_threshold: int = DEFAULT_RB10_PRESSURE_THRESHOLD
    enable_compression_proposals: bool = True
    allow_eviction_refill: bool = True
    # Anti-fabrication contract included in P0
    include_contract: bool = True
    # Desktop opt-in: physical adjacency is a hint, never an authorization.
    neighbor_seed_limit: int = 0
    neighbor_ids: Mapping[str, tuple[str, ...]] = field(default_factory=dict, repr=False, hash=False)


@dataclass(frozen=True)
class AuthorizedRecord:
    """Normalized physical record admitted by L0 AuthorizedView."""

    record_id: str
    path: str
    start_line: int
    end_line: int
    source_version: str
    session_id: str | None
    turn: int | None
    timestamp: str | None
    known_at: str | None
    user_text: str
    assistant_text: str
    raw_text: str
    entity_keys: tuple[str, ...] = ()
    supersedes_ids: tuple[str, ...] = ()
    embedding: tuple[float, ...] | None = None
    is_daily_index: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)


# Live authorization callback invoked at L4 pre-commit gate:
# returns True if (root_id, path, source_version) is STILL authorized & non-revoked.
LiveAuthChecker = Callable[[str, str, str], bool]


@dataclass(frozen=True)
class AuthorizedView:
    """Frozen L0 snapshot; sole data source for L1-L4."""

    request_id: str
    domain: str
    query: str
    now: datetime
    cutoff_turn: int | None
    auth_version: str
    allowed_paths: frozenset[str] | None
    revoked_ids: frozenset[str]
    records: tuple[AuthorizedRecord, ...]
    profile: PipelineProfile
    scoped_filter_active: bool = False
    live_auth_checker: LiveAuthChecker | None = None
    rejected_by_l0: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AdjudicationPlan:
    """Frozen L2 output: sole owner of primary ordering & selection."""

    primary_items: tuple[EvidenceItem, ...]
    anchored_dependencies: tuple[EvidenceItem, ...]
    supplement_candidates: tuple[EvidenceItem, ...]
    refill_candidates: tuple[EvidenceItem, ...]
    broad_active: bool
    event_suppressed_by_broad: bool
    dropped_reasons: Mapping[str, str] = field(default_factory=dict)
    ranking_notes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BudgetLedger:
    """Exact token accounting reconciled against Renderer.dry_run."""

    total_budget: int
    p0_tokens: int
    p1_tokens: int
    p2_floor_requested: int
    p2_tokens_used: int
    p2_floor_returned: int
    p3_refill_tokens: int
    final_tokens: int
    dry_run_calls: int
    reclaimed_items: int
    eviction_refill_recovered: int
    compressed_items: int
    saved_by_compression: int
    dedup_skipped: int


@dataclass(frozen=True)
class PackingPlan:
    """Frozen L3 output consumed verbatim by L4 Renderer."""

    p1_primary: tuple[EvidenceItem, ...]
    p1_anchored: tuple[EvidenceItem, ...]
    p2_verbatim: tuple[EvidenceItem, ...]
    p2_date_clues: tuple[tuple[str, tuple[str, ...]], ...]  # (date_clue_text, cited_item_ids)
    p2_events: tuple[EvidenceItem, ...]
    p2_broad: tuple[EvidenceItem, ...]
    p3_neighbors: tuple[EvidenceItem, ...]
    p3_recent: tuple[EvidenceItem, ...]
    text_overrides: Mapping[str, str]  # item_id -> compressed assistant text (verbatim user preserved)
    dropped_reasons: Mapping[str, str]
    ledger: BudgetLedger


@dataclass(frozen=True)
class DeliveredSpan:
    """Verified character range of an evidence item inside the final prompt text."""

    item_id: str
    channel: str
    root_id: str
    source_version: str
    char_start: int
    char_end: int
    user_verbatim_intact: bool


@dataclass(frozen=True)
class StageTrace:
    """End-to-end causal trace from L0 admission to final prompt span."""

    request_id: str
    profile_name: str
    l0_admitted: int
    l0_rejected: Mapping[str, str]
    l1_channel_counts: Mapping[str, int]
    l2_primary_ids: tuple[str, ...]
    l2_dropped: Mapping[str, str]
    l3_dropped: Mapping[str, str]
    delivered_spans: tuple[DeliveredSpan, ...]
    commit_ok: bool
    commit_reject_reason: str | None = None
    elapsed_ms: float = 0.0


@dataclass(frozen=True)
class RenderReceipt:
    """Final L4 output delivered to caller / answering model."""

    text: str
    final_tokens: int
    plan: PackingPlan
    trace: StageTrace
    commit_ok: bool
    commit_reject_reason: str | None = None
