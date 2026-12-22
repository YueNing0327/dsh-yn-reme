#!/usr/bin/env python3
"""Unified Config-Driven Dispatch Facade for `nextgen_v11_baseline` (Closes M6-P1-02).

Consumes the single canonical `DEFAULT_CONFIG` (or a caller-supplied `NextGenV11BaselineConfig`)
and explicitly routes EVERY baseline component according to its tier flags:
  - 🟢 Default-ON Green-Frozen (8 flags)
  - 🟡 Default-OFF Experimental (4 flags)
  - 🔴 Locked-Disabled (3 flags; enforced by `NextGenV11BaselineConfig`)

Explicit Packaging Boundaries (honestly declared, never overstated):
  - `enable_rb10_bpg`: packages the verified Strict-OOD stacked GBDT pruner weights
    (`weights/student_pruner_stacked_gbdt_for_{500k,1m}_ood.json`); the upstream BEAM
    retrieval & packet builder harness resides externally.
  - `enable_trigger_cir`: provides the UTC due-window normalization hook
    (`resolve_cir_calendar_window`); full natural-language calendar interval parsing
    resides in the external TriggerBench experiment harness.

100% pure Python stdlib, deterministic, zero network calls.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

try:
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
    )
    from .episodic_frame_v31_failclosed import (
        EpisodicFrameV31Config,
        enhance_packet_with_episodic_frames_v31,
    )
    from .judge_receipt_auditor import (
        default_rubric_scorer,
        verify_judge_receipts_in_memory,
    )
    from .state_resolver_v231 import (
        StateLedgerV231,
        inject_dynamic_state_layer_v231,
    )
    from .trigger_overlay_v3_clean import (
        ColdChunkCandidate,
        DEFAULT_GATEKEEPER_MODEL_PATH,
        OverlayRecord,
        PureJsonGBDT,
        StateOverlayEngineV3,
        audit_chunk_suppression_decisions,
        evaluate_vba_counter_evidence_gate,
        resolve_cir_calendar_window,
        score_gatekeeper_5kb_body_only,
    )
    from .zero_regression_gate import evaluate_zero_regression_gate
except ImportError:
    from config import (  # type: ignore[no-redef]
        BASELINE_VERSION,
        DEFAULT_CONFIG,
        DEFAULT_OFF_EXPERIMENTAL_FLAGS,
        DEFAULT_ON_FLAGS,
        LOCKED_DISABLED_FLAGS,
        NextGenV11BaselineConfig,
    )
    from dynamic_knapsack_allocator_v2 import (  # type: ignore[no-redef]
        DynamicBudgetConfigV2,
        SlotCandidate,
        allocate_assistant_knapsack_v2,
    )
    from episodic_frame_v31_failclosed import (  # type: ignore[no-redef]
        EpisodicFrameV31Config,
        enhance_packet_with_episodic_frames_v31,
    )
    from judge_receipt_auditor import (  # type: ignore[no-redef]
        default_rubric_scorer,
        verify_judge_receipts_in_memory,
    )
    from state_resolver_v231 import (  # type: ignore[no-redef]
        StateLedgerV231,
        inject_dynamic_state_layer_v231,
    )
    from trigger_overlay_v3_clean import (  # type: ignore[no-redef]
        ColdChunkCandidate,
        DEFAULT_GATEKEEPER_MODEL_PATH,
        OverlayRecord,
        PureJsonGBDT,
        StateOverlayEngineV3,
        audit_chunk_suppression_decisions,
        evaluate_vba_counter_evidence_gate,
        resolve_cir_calendar_window,
        score_gatekeeper_5kb_body_only,
    )
    from zero_regression_gate import evaluate_zero_regression_gate  # type: ignore[no-redef]

FACADE_VERSION = "nextgen-v11-pipeline-facade-v1.0"
WEIGHTS_DIR = Path(__file__).resolve().parents[1] / "weights"


class NextGenV11BaselinePipeline:
    """Single config-driven dispatch entry point consuming `DEFAULT_CONFIG`."""

    def __init__(self, config: NextGenV11BaselineConfig = DEFAULT_CONFIG) -> None:
        if not isinstance(config, NextGenV11BaselineConfig):
            raise TypeError(f"config must be NextGenV11BaselineConfig, got {type(config).__name__}")
        self.config = config

    def describe_routing(self) -> Dict[str, Any]:
        """Return explicit routing matrix & external boundary disclosures."""
        return {
            "facade_version": FACADE_VERSION,
            "baseline_version": self.config.baseline_version,
            "config_fingerprint": self.config.config_fingerprint(),
            "budget_tokens": self.config.budget_tokens,
            "default_on_flags": {f: getattr(self.config, f) for f in DEFAULT_ON_FLAGS},
            "experimental_flags": {f: getattr(self.config, f) for f in DEFAULT_OFF_EXPERIMENTAL_FLAGS},
            "locked_disabled_flags": {f: getattr(self.config, f) for f in LOCKED_DISABLED_FLAGS},
            "external_boundaries": {
                "enable_rb10_bpg": "ships_verified_ood_weights_only_upstream_harness_external",
                "enable_trigger_cir": "ships_utc_due_window_hook_full_cir_parser_external",
            },
        }

    def get_rb10_bpg_weight_paths(self) -> Dict[str, Any]:
        """Resolve packaged Strict-OOD RB10-BPG weight artifacts when `enable_rb10_bpg=True`."""
        if not self.config.enable_rb10_bpg:
            return {"enabled": False, "weights": {}}
        return {
            "enabled": True,
            "boundary": "weights_packaged_upstream_rb10_bpg_harness_external",
            "weights": {
                "500k_ood": str(WEIGHTS_DIR / "student_pruner_stacked_gbdt_for_500k_ood.json"),
                "1m_ood": str(WEIGHTS_DIR / "student_pruner_stacked_gbdt_for_1m_ood.json"),
            },
        }

    def run_gatekeeper(
        self,
        raw_text: str,
        *,
        model_path: Optional[Path] = DEFAULT_GATEKEEPER_MODEL_PATH,
        model: Optional[PureJsonGBDT] = None,
        threshold: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Dispatch 5KB Body-Only 28-tree GBDT Gatekeeper according to `enable_gatekeeper_5kb_body_only`."""
        if not self.config.enable_gatekeeper_5kb_body_only:
            return {
                "enabled": False,
                "allow_extract": True,
                "blocked": False,
                "mode": "gatekeeper_disabled_by_config",
            }
        res = score_gatekeeper_5kb_body_only(
            raw_text,
            model_path=model_path,
            model=model,
            threshold=threshold,
        )
        res["enabled"] = True
        return res

    def run_dynamic_knapsack_v2(
        self,
        *,
        slots: Sequence[SlotCandidate],
        question: str,
        b_asst_avail: int,
        render_spans_fn: Callable[..., Tuple[str, Tuple[str, ...]]],
        verify_fidelity_fn: Callable[..., bool],
        format_and_count_fn: Callable[[Dict[int, str]], Tuple[str, int]],
        target_base_budget: Optional[int] = None,
        count_tokens: Callable[[str], int],
        knapsack_cfg: Optional[DynamicBudgetConfigV2] = None,
    ) -> Dict[str, Any]:
        """Dispatch Dynamic Utility Knapsack v2 according to `enable_dynamic_knapsack_v2`."""
        if not self.config.enable_dynamic_knapsack_v2:
            raw_map = {s.turn_id: s.orig_text for s in slots}
            mem_txt, mem_tok = format_and_count_fn(raw_map)
            return {
                "enabled": False,
                "mode": "dynamic_knapsack_v2_disabled_by_config",
                "memory_text": mem_txt,
                "memory_tokens": mem_tok,
                "fidelity_failures": 0,
            }
        budget = target_base_budget if target_base_budget is not None else self.config.budget_tokens
        res = allocate_assistant_knapsack_v2(
            slots=list(slots),
            question=question,
            b_asst_avail=b_asst_avail,
            cfg=knapsack_cfg or DynamicBudgetConfigV2(),
            render_spans_fn=render_spans_fn,
            verify_fidelity_fn=verify_fidelity_fn,
            format_and_count_fn=format_and_count_fn,
            target_base_budget=budget,
            count_tokens=count_tokens,
        )
        res["enabled"] = True
        return res

    def run_overlay_query(
        self,
        *,
        engine: StateOverlayEngineV3,
        query_text: str,
        now_ts: datetime,
        base_pos: int,
        cold_chunks: List[ColdChunkCandidate],
        knowledge_time: Optional[datetime] = None,
        is_historical_query: bool = False,
        max_due_items: int = 3,
        max_state_items: int = 3,
    ) -> Dict[str, Any]:
        """Dispatch StateOverlayEngineV3 respecting clock filter, terminal isolation, and dynamic audit flags."""
        ov = engine.resolve_for_query(
            query_text=query_text,
            now_ts=now_ts,
            base_pos=base_pos,
            cold_chunks=cold_chunks,
            knowledge_time=knowledge_time,
            is_historical_query=is_historical_query,
            max_due_items=max_due_items if self.config.enable_actionable_clock_filter else 0,
            max_state_items=max_state_items,
            enable_tombstone_suppression=self.config.enable_wait_terminal_isolation,
            enable_resident_active_ledger=self.config.enable_resident_active_ledger,
        )
        audit_report = (
            audit_chunk_suppression_decisions(ov.chunk_decisions, ov.projected_key_states)
            if self.config.enable_dynamic_non_terminal_audit
            else {"enabled": False, "gate_passed": None}
        )
        return {
            "overlay_output": ov,
            "dynamic_non_terminal_audit": audit_report,
            "actionable_clock_filter_enabled": self.config.enable_actionable_clock_filter,
            "wait_terminal_isolation_enabled": self.config.enable_wait_terminal_isolation,
        }

    def run_vba_gate(
        self,
        *,
        slot: OverlayRecord,
        post_open_blocks: Sequence[Mapping[str, Any]],
        base_pos: int,
        cutoff_dt: datetime,
        nli_result: Optional[Mapping[str, Any]] = None,
        evidence_texts_by_turn: Optional[Mapping[int, str]] = None,
    ) -> Dict[str, Any]:
        """Dispatch read-side VBA gate strictly via `config.enable_trigger_vba_gate`."""
        return evaluate_vba_counter_evidence_gate(
            slot=slot,
            post_open_blocks=post_open_blocks,
            base_pos=base_pos,
            cutoff_dt=cutoff_dt,
            nli_result=nli_result,
            evidence_texts_by_turn=evidence_texts_by_turn,
            enable_trigger_vba_gate=self.config.enable_trigger_vba_gate,
        )

    def run_cir(self, *, due_at: Optional[datetime]) -> Dict[str, Any]:
        """Dispatch CIR UTC due-window hook strictly via `config.enable_trigger_cir`."""
        res = resolve_cir_calendar_window(
            due_at=due_at,
            enable_trigger_cir=self.config.enable_trigger_cir,
        )
        res["boundary"] = "utc_due_window_hook_only_full_cir_parser_external"
        return res

    def run_episodic_frames(
        self,
        *,
        base_memory_text: str,
        question: str,
        now_utc_us: Optional[int],
        frames: Sequence[Mapping[str, Any]],
        auth_tid_set: Set[int],
        ordinal_map: Mapping[int, Any],
        count_tokens: Callable[[str], int],
        turns: Optional[Sequence[Mapping[str, Any]]] = None,
        expected_domain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Dispatch V3.1 Fail-Closed Episodic Frames strictly via `config.enable_eo_frames` / `enable_sum_frames`."""
        ef_cfg = EpisodicFrameV31Config(
            enable_eo_frames=self.config.enable_eo_frames,
            enable_sum_frames=self.config.enable_sum_frames,
            budget_tokens=self.config.budget_tokens,
        )
        return enhance_packet_with_episodic_frames_v31(
            base_memory_text=base_memory_text,
            question=question,
            now_utc_us=now_utc_us,
            frames=frames,
            auth_tid_set=auth_tid_set,
            ordinal_map=ordinal_map,
            count_tokens=count_tokens,
            turns=turns,
            expected_domain=expected_domain,
            cfg=ef_cfg,
        )

    def run_state_v231(
        self,
        *,
        memory_text: str,
        question: str,
        now: datetime,
        ledger: StateLedgerV231,
        authorized_turn_ids: Set[int],
        count_tokens: Callable[[str], int],
    ) -> Dict[str, Any]:
        """Dispatch State V2.3.1 strictly via `config.enable_state_v231`."""
        return inject_dynamic_state_layer_v231(
            memory_text=memory_text,
            question=question,
            now=now,
            ledger=ledger,
            authorized_turn_ids=authorized_turn_ids,
            count_tokens=count_tokens,
            budget_tokens=self.config.budget_tokens,
            enable_state_v231=self.config.enable_state_v231,
        )

    def run_zero_regression_gate(
        self,
        *,
        wins: int,
        losses: int,
        ties: int = 0,
        triggered_items: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Dispatch Strict Zero-Regression Gate via `config.enable_strict_zero_regression_gate`."""
        if not self.config.enable_strict_zero_regression_gate:
            return {"enabled": False, "zero_regression_passed": None, "mode": "gate_disabled_by_config"}
        res = evaluate_zero_regression_gate(
            wins=wins,
            losses=losses,
            ties=ties,
            triggered_items=triggered_items,
        )
        res["enabled"] = True
        return res

    def run_judge_receipt_audit(
        self,
        *,
        ans_rows: Sequence[Mapping[str, Any]],
        jdg_rows: Sequence[Mapping[str, Any]],
        per_item: Sequence[Mapping[str, Any]],
        rubrics_by_order: Mapping[int, Sequence[str]],
        expected_orders: Optional[Sequence[int]] = None,
        arms: Sequence[str] = ("arm_a", "arm_b"),
        scorer_fn: Callable[[Mapping[str, Any], Mapping[str, Mapping[str, Any]]], Dict[str, Any]] = default_rubric_scorer,
        score_tol: float = 1e-12,
    ) -> Dict[str, Any]:
        """Dispatch SQLite Judge Receipt Auditor via `config.enable_judge_receipt_recompute_audit`."""
        if not self.config.enable_judge_receipt_recompute_audit:
            return {"enabled": False, "audit_passed": None, "mode": "auditor_disabled_by_config"}
        res = verify_judge_receipts_in_memory(
            ans_rows=ans_rows,
            jdg_rows=jdg_rows,
            per_item=per_item,
            rubrics_by_order=rubrics_by_order,
            expected_orders=expected_orders,
            arms=arms,
            scorer_fn=scorer_fn,
            score_tol=score_tol,
        )
        res["enabled"] = True
        return res
