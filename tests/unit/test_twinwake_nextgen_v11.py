"""Unit and integration tests for reme.twinwake.nextgen_v11 green-frozen components."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import pytest

from reme.twinwake.nextgen_v11 import (
    DEFAULT_CONFIG,
    NextGenV11BaselineConfig,
    NextGenV11BaselinePipeline,
    should_enable_knapsack_v2,
)
from reme.twinwake.nextgen_v11.episodic_frame_v31_failclosed import (
    enrich_frames_v31_failclosed,
)
from reme.twinwake.nextgen_v11.judge_receipt_auditor import verify_judge_receipts_in_memory
from reme.twinwake.nextgen_v11.trigger_overlay_v3_clean import (
    ChunkSuppressionDecision,
    ProState,
    ProjectedKeyState,
    PureJsonGBDT,
    audit_chunk_suppression_decisions,
    has_quote_lexical_overlap,
    score_gatekeeper_5kb_body_only,
)
from reme.twinwake.nextgen_v11.zero_regression_gate import evaluate_zero_regression_gate
from reme.twinwake.l4_pack import build_runtime_trace, v11_knapsack_enabled


WEIGHTS_GK = (
    Path(__file__).resolve().parents[2]
    / "reme"
    / "twinwake"
    / "nextgen_v11"
    / "weights"
    / "state_change_gatekeeper.json"
)


def test_default_config_contract_and_strict_types():
    assert DEFAULT_CONFIG.enable_rb10_bpg is True
    assert DEFAULT_CONFIG.enable_dynamic_knapsack_v2 is True
    assert DEFAULT_CONFIG.enable_gatekeeper_5kb_body_only is True
    assert DEFAULT_CONFIG.enable_eo_frames is False
    assert DEFAULT_CONFIG.enable_state_v231 is False
    assert DEFAULT_CONFIG.enable_sum_frames is False
    assert DEFAULT_CONFIG.enable_resident_active_ledger is False
    assert DEFAULT_CONFIG.enable_prior_based_extraction is False

    with pytest.raises(TypeError):
        NextGenV11BaselineConfig(enable_trigger_cir="False")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        NextGenV11BaselineConfig(budget_tokens=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        NextGenV11BaselineConfig(enable_sum_frames=True)


def test_real_28_tree_gatekeeper_leaf_mutation_changes_output():
    assert WEIGHTS_GK.is_file()
    sample = "[2026-03-01T10:00:00Z] Actually cancel my gym membership starting tomorrow."
    res1 = score_gatekeeper_5kb_body_only(sample, model_path=WEIGHTS_GK)
    assert res1["threshold"] == pytest.approx(0.55)
    assert res1["model_trees"] == 28
    assert 0.0 <= res1["gatekeeper_prob"] <= 1.0

    raw = json.loads(WEIGHTS_GK.read_text(encoding="utf-8"))
    mutated = copy.deepcopy(raw)
    for tree in mutated["trees"]:
        for node in tree:
            if isinstance(node, list) and len(node) == 1:
                node[0] = float(node[0]) - 1.5
    gbdt2 = PureJsonGBDT(mutated)
    res2 = score_gatekeeper_5kb_body_only(sample, model=gbdt2)
    assert res2["gatekeeper_prob"] != res1["gatekeeper_prob"]


def test_pressure_gate_light_vs_heavy():
    light = should_enable_knapsack_v2(
        budget=4500, estimated_total_tokens=3200, has_evicted_candidates=False, tight_headroom=1300
    )
    assert light.trigger_knapsack is False
    heavy = should_enable_knapsack_v2(
        budget=4500, estimated_total_tokens=4480, has_evicted_candidates=True, tight_headroom=20
    )
    assert heavy.trigger_knapsack is True


def test_episodic_frame_v31_rejects_missing_empty_and_tuple_sources():
    turns = [{"turn_id": 1, "spoken_at_utc_us": 1000, "known_at_utc_us": 1000, "text": "hello"}]
    bad_frames = [
        {"turn_id": 1, "frame": "User said hello"},
        {"turn_id": 1, "frame": "User said hello", "source_turn_ids": []},
        {"turn_id": 1, "frame": "User said hello", "source_turn_ids": (1,)},
    ]
    out, stats = enrich_frames_v31_failclosed(bad_frames, turns=turns)
    assert out == []
    assert sum(v for k, v in stats.items() if k.startswith("rejected_") and isinstance(v, int)) >= 3


def test_vba_word_boundary_and_dynamic_non_terminal_audit():
    assert has_quote_lexical_overlap("oven", "woven proven ovens") is False
    assert has_quote_lexical_overlap("....", "....") is False
    assert has_quote_lexical_overlap("rotated API key", "I already rotated API key yesterday") is True

    projected = {
        "k1": ProjectedKeyState(
            state_key="k1",
            pro_state=ProState.RESOLVED_TOMBSTONE,
            has_explicit_terminal_evidence=True,
            has_conflict=False,
            tainted_turn_ids=(1,),
        ),
        "k2": ProjectedKeyState(
            state_key="k2",
            pro_state=ProState.SUPPRESSED_WAIT,
            has_explicit_terminal_evidence=False,
            has_conflict=False,
            tainted_turn_ids=(),
        ),
    }
    decisions = [
        ChunkSuppressionDecision(
            chunk_id="c1",
            decision="SUPPRESSED",
            matched_tainted_turn_ids=(1,),
            matched_state_keys=("k1",),
            matched_pro_states=("RESOLVED_TOMBSTONE",),
            reason="done",
        ),
        ChunkSuppressionDecision(
            chunk_id="c2",
            decision="SUPPRESSED",
            matched_tainted_turn_ids=(2,),
            matched_state_keys=("k2",),
            matched_pro_states=("SUPPRESSED_WAIT",),
            reason="fault_injection",
        ),
    ]
    audit = audit_chunk_suppression_decisions(decisions, projected)
    assert audit["suppressed_chunks_by_terminal"] == 1
    assert audit["suppressed_chunks_by_non_terminal"] == 1
    assert audit["gate_passed"] is False


def test_judge_receipt_auditor_rejects_empty_and_overflow():
    res_empty = verify_judge_receipts_in_memory(
        ans_rows=[],
        jdg_rows=[],
        per_item=[],
        rubrics_by_order={},
        expected_orders=[],
        arms=[],
    )
    assert res_empty["audit_passed"] is False

    res_tol = verify_judge_receipts_in_memory(
        ans_rows=[],
        jdg_rows=[],
        per_item=[],
        rubrics_by_order={},
        expected_orders=[1],
        arms=["arm_a"],
        score_tol=10**400,
    )
    assert res_tol["audit_passed"] is False
    assert "invalid_score_tol" in res_tol["failure_reasons"]


def test_zero_regression_gate_and_l4_runtime_trace(monkeypatch):
    assert evaluate_zero_regression_gate(wins=5, losses=1)["zero_regression_passed"] is False
    assert evaluate_zero_regression_gate(wins=1, losses=0)["zero_regression_passed"] is True

    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")
    assert v11_knapsack_enabled() is True
    trace = build_runtime_trace(
        memory_tokens=4420,
        evicted_count=2,
        rb10_stats={"enabled": True, "triggered": True},
        v11_stats={"enabled": True, "pressure_gated": True, "gate_reason": "evicted_candidates"},
    )
    assert trace["v11_knapsack_enabled"] is True
    assert trace["v11_pressure_gated"] is True
    assert trace["v11_gate_reason"] == "evicted_candidates"

    facade = NextGenV11BaselinePipeline(config=DEFAULT_CONFIG)
    assert facade.config.enable_dynamic_knapsack_v2 is True
