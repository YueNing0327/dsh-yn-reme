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
        v11_stats={
            "enabled": True,
            "pressure_gated": True,
            "gate_reason": "evicted_candidates",
            "allocator_called": True,
            "allocator_adopted": True,
            "allocated_changed": True,
            "saved_tokens": 120,
            "recovered_blocks": 1,
            "fallback_reason": None,
        },
    )
    assert trace["v11_knapsack_enabled"] is True
    assert trace["v11_pressure_gated"] is True
    assert trace["v11_gate_reason"] == "evicted_candidates"
    assert trace["v11_allocator_called"] is True
    assert trace["v11_allocator_adopted"] is True
    assert trace["v11_allocated_changed"] is True
    assert trace["v11_saved_tokens"] == 120
    assert trace["v11_recovered_blocks"] == 1
    assert trace["v11_fallback_reason"] is None

    facade = NextGenV11BaselinePipeline(config=DEFAULT_CONFIG)
    assert facade.config.enable_dynamic_knapsack_v2 is True


# ---------------------------------------------------------------------------
# End-to-end l4_pack <-> Dynamic Knapsack v2 wiring tests (P1-2)
# ---------------------------------------------------------------------------

def _make_l4_entry(cid: str, body: str, *, path: str, turn: int, ts: str):
    from dataclasses import dataclass, field
    from datetime import datetime

    @dataclass
    class _Chunk:
        id: str
        path: str
        start_line: int
        end_line: int
        metadata: dict = field(default_factory=dict)

    @dataclass
    class _Entry:
        chunk: _Chunk
        source: dict
        body: str
        first_time: datetime | None
        last_time: datetime | None

    dt = datetime.fromisoformat(ts)
    chunk = _Chunk(cid, path, 1, 10, {"section_idx": 0})
    source = {
        "source_id": cid,
        "path": path,
        "start_line": 1,
        "end_line": 10,
        "turn": turn,
        "time": ts,
        "utterances": [{"speaker": "user", "text": body}],
    }
    return _Entry(chunk, source, body, dt, dt)


class _ScoredStub:
    def __init__(self, score: float):
        self.scores = score


def _build_abc_edge_case():
    """Build the A/B/C three-evidence budget-edge case from Steno-V11 Review §02."""
    filler_sentences = [
        f"Early architecture review round {i} discussed minor naming conventions, generic boilerplate logging options, and peripheral UI theme colors without reaching a final decision."
        for i in range(1, 26)
    ]
    body_a = (
        "Early proposal Plan Alpha suggested a monolithic SQLite cache for all sessions. "
        + " ".join(filler_sentences)
        + " Preliminary draft notes for Plan Alpha were archived on 2026-04-02."
    )
    body_c = (
        "Final decision on 2026-04-12: we selected Plan Beta (sharded WAL index) as the production architecture."
    )
    body_b = (
        "Reason Plan Alpha was rejected on 2026-04-10: Plan Alpha caused severe write-lock contention above 50 concurrent readers."
    )
    evidence = {
        "ev_A": _make_l4_entry("ev_A", body_a, path="daily/2026-04-02/plan_a.md", turn=1, ts="2026-04-02T10:00:00+08:00"),
        "ev_B": _make_l4_entry("ev_B", body_b, path="daily/2026-04-10/reason_b.md", turn=2, ts="2026-04-10T14:00:00+08:00"),
        "ev_C": _make_l4_entry("ev_C", body_c, path="daily/2026-04-12/decision_c.md", turn=3, ts="2026-04-12T16:00:00+08:00"),
    }
    selected = ["ev_A", "ev_C", "ev_B"]
    scored = {
        "ev_A": _ScoredStub(0.95),
        "ev_C": _ScoredStub(0.88),
        "ev_B": _ScoredStub(0.84),
    }
    return evidence, selected, scored


def test_l4_pack_v11_high_pressure_abc_recovers_evicted_edge_evidence(monkeypatch):
    """Under tight budget pressure, V11=1 calls allocate_assistant_knapsack_v2, compresses A, and recovers B."""
    from reme.twinwake.l4_pack import ANTI_FABRICATION_CONTRACT, clear_card, pack_l4_context
    from reme.twinwake.rb_v10_distill_bala.sentence_split import count_tokens_approx

    evidence, selected, scored = _build_abc_edge_case()
    # Budget fits A + C + contract + headers, but evicts B under naive greedy V11=0.
    contract_toks = count_tokens_approx(ANTI_FABRICATION_CONTRACT)
    tight_budget = (
        count_tokens_approx(evidence["ev_A"].body)
        + count_tokens_approx(evidence["ev_C"].body)
        + contract_toks
        + 45
    )
    query = "Which plan was finally selected (Plan Alpha or Plan Beta), and why was Plan Alpha rejected?"

    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "0")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    ans_off, asm_off, _ = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        scored,
        lambda s: f"{s:.2f}",
        count_tokens_approx,
        budget=tight_budget,
        query=query,
    )
    ids_off = [s["source_id"] for s in asm_off["sections"]]
    assert "ev_A" in ids_off and "ev_C" in ids_off
    assert "ev_B" not in ids_off
    assert "write-lock contention" not in ans_off
    assert asm_off["nextgen_v11"]["enabled"] is False
    assert asm_off["nextgen_v11"]["allocator_called"] is False
    assert asm_off["nextgen_v11"]["allocator_adopted"] is False
    assert asm_off["nextgen_v11"]["allocated_changed"] is False
    assert asm_off["tokens"] <= tight_budget

    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")
    ans_on, asm_on, _ = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        scored,
        lambda s: f"{s:.2f}",
        count_tokens_approx,
        budget=tight_budget,
        query=query,
    )
    ids_on = [s["source_id"] for s in asm_on["sections"]]
    v11 = asm_on["nextgen_v11"]
    rt = asm_on["runtime_trace"]

    assert v11["enabled"] is True
    assert v11["pressure_gated"] is True
    assert v11["gate_reason"] == "evicted_candidates"
    assert v11["allocator_called"] is True
    assert v11["allocator_adopted"] is True
    assert v11["allocated_changed"] is True
    assert v11["fallback"] is False
    assert v11["fallback_reason"] is None
    assert v11["recovered_blocks"] >= 1
    assert "ev_B" in ids_on and "ev_C" in ids_on
    assert "write-lock contention" in ans_on
    assert "Plan Beta" in ans_on
    assert ans_on != ans_off
    assert asm_on["tokens"] <= tight_budget
    assert count_tokens_approx(ans_on) <= tight_budget
    assert rt["v11_allocator_called"] is True
    assert rt["v11_allocator_adopted"] is True
    assert rt["v11_allocated_changed"] is True
    assert rt["v11_recovered_blocks"] >= 1
    assert rt["v11_fallback_reason"] is None


def test_l4_pack_v11_light_pressure_passthrough_zero_perturbation(monkeypatch):
    """Under loose budget (no eviction, headroom >= 85), V11=1 does not call allocator and output matches V11=0."""
    from reme.twinwake.l4_pack import clear_card, pack_l4_context
    from reme.twinwake.nextgen_v11 import dynamic_knapsack_allocator_v2 as knap_mod
    from reme.twinwake.rb_v10_distill_bala.sentence_split import count_tokens_approx

    evidence = {
        "c1": _make_l4_entry(
            "c1",
            "On 2026-05-10 we confirmed the deployment window is 09:00 UTC.",
            path="daily/2026-05-10/n1.md",
            turn=1,
            ts="2026-05-10T09:00:00+08:00",
        ),
        "c2": _make_l4_entry(
            "c2",
            "On 2026-05-11 the backup cluster passed health checks.",
            path="daily/2026-05-11/n2.md",
            turn=2,
            ts="2026-05-11T09:00:00+08:00",
        ),
    }
    selected = ["c1", "c2"]
    scored = {"c1": _ScoredStub(0.92), "c2": _ScoredStub(0.85)}

    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    ans_off, asm_off, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=4500, query="deployment window"
    )

    call_count = {"n": 0}
    orig_alloc = knap_mod.allocate_assistant_knapsack_v2

    def _spy_alloc(*args, **kwargs):
        call_count["n"] += 1
        return orig_alloc(*args, **kwargs)

    monkeypatch.setattr(knap_mod, "allocate_assistant_knapsack_v2", _spy_alloc)
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")
    ans_on, asm_on, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=4500, query="deployment window"
    )

    assert call_count["n"] == 0
    assert ans_on == ans_off
    assert asm_on["sections"] == asm_off["sections"]
    assert asm_on["nextgen_v11"]["enabled"] is True
    assert asm_on["nextgen_v11"]["pressure_gated"] is False
    assert asm_on["nextgen_v11"]["gate_reason"] == "light_pressure_passthrough"
    assert asm_on["nextgen_v11"]["allocator_called"] is False
    assert asm_on["nextgen_v11"]["allocator_adopted"] is False
    assert asm_on["nextgen_v11"]["allocated_changed"] is False


def test_l4_pack_v11_isolated_mock_verifies_exact_writeback(monkeypatch):
    """Isolated mock returns a specific valid substring combination and asserts it is written into answer."""
    from reme.twinwake.l4_pack import clear_card, pack_l4_context
    from reme.twinwake.nextgen_v11 import dynamic_knapsack_allocator_v2 as knap_mod
    from reme.twinwake.rb_v10_distill_bala.sentence_split import count_tokens_approx

    evidence, selected, scored = _build_abc_edge_case()
    tight_budget = count_tokens_approx(evidence["ev_A"].body) + count_tokens_approx(evidence["ev_C"].body) + 180

    calls = {"n": 0}
    sentinel_a = "Early proposal Plan Alpha suggested a monolithic SQLite cache for all sessions."
    sentinel_b = evidence["ev_B"].body

    def _fake_allocator(*, slots, format_and_count_fn, **kwargs):
        calls["n"] += 1
        by_path = {s.session_id: s.turn_id for s in slots}
        rendered = {
            by_path["daily/2026-04-02/plan_a.md"]: sentinel_a,
            by_path["daily/2026-04-10/reason_b.md"]: sentinel_b,
        }
        mem_txt, mem_tok = format_and_count_fn(rendered)
        return {
            "rendered_by_tid": rendered,
            "memory_text": mem_txt,
            "memory_tokens": mem_tok,
            "kept_a_tids": sorted(rendered.keys()),
            "tier_b_zeroed_tids": [],
            "selected_sent_records": [],
            "slot_diagnostics": {},
            "fidelity_failures": 0,
            "repack_mode": "dynamic_knapsack_v2",
            "asst_new_tokens": count_tokens_approx(sentinel_a) + count_tokens_approx(sentinel_b),
            "knapsack_selected_sents": 2,
            "temporal_locked_sents": 1,
            "temporal_lock_candidates": 1,
        }

    monkeypatch.setattr(knap_mod, "allocate_assistant_knapsack_v2", _fake_allocator)
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "0")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")

    ans, asm, _ = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        scored,
        lambda s: f"{s:.2f}",
        count_tokens_approx,
        budget=tight_budget,
        query="Why was Plan Alpha rejected?",
    )

    assert calls["n"] == 1
    assert sentinel_a in ans
    assert sentinel_b in ans
    assert "Early architecture review round 10" not in ans
    assert asm["nextgen_v11"]["allocator_called"] is True
    assert asm["nextgen_v11"]["allocator_adopted"] is True
    assert asm["nextgen_v11"]["allocated_changed"] is True
    assert asm["runtime_trace"]["v11_allocator_adopted"] is True
    assert asm["tokens"] <= tight_budget


def test_l4_pack_v11_exception_and_fidelity_failure_fallback_safely(monkeypatch):
    """Allocator exception or fidelity failure preserves previous valid answer and never reports adoption."""
    from reme.twinwake.l4_pack import clear_card, pack_l4_context
    from reme.twinwake.nextgen_v11 import dynamic_knapsack_allocator_v2 as knap_mod
    from reme.twinwake.rb_v10_distill_bala.sentence_split import count_tokens_approx

    evidence, selected, scored = _build_abc_edge_case()
    tight_budget = count_tokens_approx(evidence["ev_A"].body) + count_tokens_approx(evidence["ev_C"].body) + 180

    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "0")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    ans_base, asm_base, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=tight_budget, query="Plan Beta"
    )

    # 1) Runtime exception inside allocator
    def _boom(*args, **kwargs):
        raise RuntimeError("simulated_knapsack_crash")

    monkeypatch.setattr(knap_mod, "allocate_assistant_knapsack_v2", _boom)
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")
    ans_err, asm_err, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=tight_budget, query="Plan Beta"
    )
    assert ans_err == ans_base
    assert asm_err["tokens"] == asm_base["tokens"]
    v11_err = asm_err["nextgen_v11"]
    assert v11_err["pressure_gated"] is True
    assert v11_err["allocator_called"] is True
    assert v11_err["allocator_adopted"] is False
    assert v11_err["allocated_changed"] is False
    assert v11_err["fallback"] is True
    assert v11_err["fallback_reason"] == "RuntimeError: simulated_knapsack_crash"
    assert asm_err["runtime_trace"]["v11_allocator_adopted"] is False
    assert asm_err["runtime_trace"]["v11_fallback_reason"] == "RuntimeError: simulated_knapsack_crash"

    # 2) Fidelity failure reported by allocator
    def _bad_fidelity(*args, **kwargs):
        return {
            "rendered_by_tid": {},
            "memory_text": "",
            "memory_tokens": 0,
            "kept_a_tids": [],
            "tier_b_zeroed_tids": [],
            "selected_sent_records": [],
            "slot_diagnostics": {},
            "fidelity_failures": 1,
            "repack_mode": "dynamic_knapsack_v2",
            "asst_new_tokens": 0,
            "knapsack_selected_sents": 0,
            "temporal_locked_sents": 0,
            "temporal_lock_candidates": 0,
        }

    monkeypatch.setattr(knap_mod, "allocate_assistant_knapsack_v2", _bad_fidelity)
    ans_fid, asm_fid, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=tight_budget, query="Plan Beta"
    )
    assert ans_fid == ans_base
    assert asm_fid["nextgen_v11"]["allocator_called"] is True
    assert asm_fid["nextgen_v11"]["allocator_adopted"] is False
    assert asm_fid["nextgen_v11"]["fallback"] is True
    assert asm_fid["nextgen_v11"]["fallback_reason"] == "fidelity_failure:1"


def test_l4_pack_v11_strictly_obeys_4500_hard_cap_on_heavy_transcripts(monkeypatch):
    """Heavy multi-turn transcripts (> 4,500 tokens) stay strictly <= 4,500 under V11=1 and differ from V11=0."""
    from reme.twinwake.l4_pack import DEFAULT_BUDGET, clear_card, pack_l4_context
    from reme.twinwake.rb_v10_distill_bala.sentence_split import count_tokens_approx

    long_asst = (
        "Sure, here is a detailed breakdown of the project schedule. "
        + " ".join(
            f"Background note {k}: routine coordination across teams continued smoothly with standard weekly check-ins."
            for k in range(1, 22)
        )
        + " Critical update on 2026-06-18: the launch budget was capped at $42,000 USD with confirmation code LAUNCH-994."
    )
    evidence = {}
    selected = []
    scored = {}
    for i in range(1, 18):
        cid = f"tx{i}"
        body = (
            f"[user @ 2026-06-{i:02d}T09:00:00+08:00] Turn {i}: confirm the launch budget and confirmation code.\n"
            f"[assistant @ 2026-06-{i:02d}T09:01:00+08:00] {long_asst}"
        )
        evidence[cid] = _make_l4_entry(
            cid, body, path=f"sessions/s_{i}.jsonl", turn=i, ts=f"2026-06-{i:02d}T09:01:00+08:00"
        )
        selected.append(cid)
        scored[cid] = _ScoredStub(1.0 - i * 0.02)

    query = "What is the launch budget and confirmation code?"
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")

    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    ans_off, asm_off, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=DEFAULT_BUDGET, query=query
    )
    assert asm_off["tokens"] <= DEFAULT_BUDGET
    assert asm_off["nextgen_v11"]["enabled"] is False
    assert asm_off["nextgen_v11"]["allocator_called"] is False

    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "1")
    ans_on, asm_on, _ = pack_l4_context(
        evidence, selected, clear_card(), scored, lambda s: f"{s:.2f}", count_tokens_approx, budget=DEFAULT_BUDGET, query=query
    )
    assert asm_on["tokens"] <= DEFAULT_BUDGET
    assert count_tokens_approx(ans_on) <= DEFAULT_BUDGET
    assert asm_on["nextgen_v11"]["pressure_gated"] is True
    assert asm_on["nextgen_v11"]["allocator_called"] is True
    assert asm_on["nextgen_v11"]["allocator_adopted"] is True
    assert asm_on["nextgen_v11"]["allocated_changed"] is True
    assert ans_on != ans_off
    assert "2026-06-18" in ans_on
    assert "LAUNCH-994" in ans_on
