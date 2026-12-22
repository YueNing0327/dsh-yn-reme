"""Integration & unit tests verifying RB-10.1 (`rb_v10_distill_bala`) with Budget-Pressure Gating in TwinWake L4 packing."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from reme.twinwake.l4_pack import clear_card, pack_l4_context
from reme.twinwake.rb_v10_distill_bala import (
    DEFAULT_WEIGHTS_PATH,
    count_tokens_approx,
    has_budget_pressure,
    verify_substring_fidelity,
)
from reme.twinwake.search import _pack


@dataclass
class _DummyChunk:
    id: str
    metadata: dict


@dataclass
class _DummyEvidence:
    chunk: _DummyChunk
    source: dict
    body: str
    first_time: datetime | None
    last_time: datetime | None


LONG_ASSISTANT = (
    "Sure, I would be happy to help you organize your entire travel and conference plan!\n"
    "First, your outbound flight departs on 2026-05-14 at 08:30 from Terminal 2. "
    "Dr. Smith recommended arriving 2.5 hours early for international check-in and security screening. "
    "You can also grab coffee near Gate B12 while waiting for boarding to begin. "
    "The hotel reservation at Grand Plaza costs $185 per night for 3 nights, totaling $555 before taxes. "
    "It includes complimentary breakfast and airport shuttle service every 30 minutes. "
    "On May 16, 2026, you have a keynote session scheduled at 14:00 in Hall A with Q&A afterward. "
    "Remember to bring your passport and printed confirmation code ZX-9042 to the registration desk. "
    "In addition, the local metro pass is a convenient way to get around downtown during off-peak hours. "
    "You might also enjoy walking along the riverfront park if the weather is pleasant in the evening. "
    "There are several souvenir shops near the main square that stay open until late. "
    "However, taxis are faster after 22:00 when train frequency drops to every 20 minutes. "
    "Another optional activity is visiting the city botanical garden on Sunday morning before departure. "
    "Most cafes in that district accept contactless payments and offer free Wi-Fi for visitors. "
    "Let me know if you need any further assistance with your itinerary or packing checklist!"
)


def _make_single_evidence():
    user_line = "请帮我核对一下酒店价格和确认码，185美元，3晚，ZX-9042。"
    body = (
        f"[user @ 2026-05-01T10:00:00+08:00] {user_line}\n"
        f"[assistant @ 2026-05-01T10:00:05+08:00] {LONG_ASSISTANT}\n"
        f"[user @ 2026-05-01T10:01:00+08:00] 好的"
    )
    ts = datetime(2026, 5, 1, 2, 0, 0, tzinfo=timezone.utc)
    ev = _DummyEvidence(
        chunk=_DummyChunk(id="c1", metadata={}),
        source={"path": "session/dialog/demo.jsonl", "start_line": 1, "end_line": 3, "turn": 1},
        body=body,
        first_time=ts,
        last_time=ts,
    )
    return {"c1": ev}, user_line, body


def _make_high_pressure_evidence(count: int = 16):
    """Build a multi-chunk evidence set exceeding 4,500 tokens so budget pressure triggers."""
    evidence = {}
    selected = []
    base_ts = datetime(2026, 5, 1, 2, 0, 0, tzinfo=timezone.utc)
    user_line = "请帮我核对一下酒店价格和确认码，185美元，3晚，ZX-9042。"
    for i in range(count):
        cid = f"c{i+1}"
        ts = base_ts + timedelta(hours=i)
        ts_str = ts.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        body = (
            f"[user @ {ts_str}] 第{i+1}条：{user_line}\n"
            f"[assistant @ {ts_str}] {LONG_ASSISTANT}\n"
            f"[user @ {ts_str}] 好的"
        )
        evidence[cid] = _DummyEvidence(
            chunk=_DummyChunk(id=cid, metadata={}),
            source={"path": f"session/dialog/demo_{i+1}.jsonl", "start_line": 1, "end_line": 3, "turn": i + 1},
            body=body,
            first_time=ts,
            last_time=ts,
        )
        selected.append(cid)
    return evidence, selected, user_line


def test_rb10_weights_present_and_compact():
    assert DEFAULT_WEIGHTS_PATH.is_file()
    assert DEFAULT_WEIGHTS_PATH.stat().st_size <= 50 * 1024


def test_budget_pressure_helper_thresholds():
    assert has_budget_pressure(estimated_total_tokens=2209, budget=4500, has_evicted_candidates=False) is False
    assert has_budget_pressure(estimated_total_tokens=3800, budget=4500, has_evicted_candidates=False) is False
    assert has_budget_pressure(estimated_total_tokens=3801, budget=4500, has_evicted_candidates=False) is True
    assert has_budget_pressure(estimated_total_tokens=2000, budget=4500, has_evicted_candidates=True) is True


def test_no_budget_pressure_skips_folding_and_preserves_assistant_verbatim(monkeypatch):
    """Mandatory Test 1: Comfortable budget (<= 3,800 tok, no evicted candidates) -> 0 folding, verbatim preserved."""
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    evidence, user_line, orig_body = _make_single_evidence()

    answer, assembly, _card = pack_l4_context(
        evidence,
        ["c1"],
        clear_card(),
        {},
        lambda _s: "1.0",
        count_tokens_approx,
        budget=4500,
        query="What is the Grand Plaza hotel cost and confirmation code?",
    )

    stats = assembly["rb10_distill_bala"]
    assert stats["enabled"] is True
    assert stats["triggered"] is False
    assert stats["skipped_reason"] == "no_budget_pressure"
    assert stats["long_assistants_folded"] == 0
    assert stats["saved_tokens"] == 0
    assert assembly["tokens"] <= 3800
    assert LONG_ASSISTANT in answer
    assert f"[user @ 2026-05-01T10:00:00+08:00] {user_line}" in answer
    assert evidence["c1"].body == orig_body


def test_budget_pressure_triggers_rb10_folding_under_4500_cap(monkeypatch):
    """Mandatory Test 2: Budget pressure (> 3,800 tok / evicted hits) -> triggers 38KB Stacked-GBDT + Bala <= 4,500."""
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    evidence, selected, user_line = _make_high_pressure_evidence(count=16)
    orig_bodies = {k: v.body for k, v in evidence.items()}

    answer, assembly, _card = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        {},
        lambda _s: "1.0",
        count_tokens_approx,
        budget=4500,
        query="What is the Grand Plaza hotel cost and confirmation code?",
    )

    stats = assembly["rb10_distill_bala"]
    assert stats["enabled"] is True
    assert stats["triggered"] is True
    assert stats["skipped_reason"] is None
    assert stats["long_assistants_seen"] >= 1
    assert stats["long_assistants_folded"] >= 1
    assert stats["saved_tokens"] > 0
    assert assembly["tokens"] <= 4500
    assert "[...]" in answer
    assert f"第1条：{user_line}" in answer
    assert "2026-05-14" in answer
    assert "【作答契约】" in answer

    # Evidence objects MUST NOT be mutated in place (preserves NativeSeal fingerprint)
    for k, orig in orig_bodies.items():
        assert evidence[k].body == orig

    # Verify substring fidelity on the first folded assistant block
    asst_marker = "[assistant @ 2026-05-01T02:00:00+00:00] "
    s_idx = answer.index(asst_marker) + len(asst_marker)
    e_idx = answer.index("\n[user @ 2026-05-01T02:00:00+00:00] 好的", s_idx)
    folded_asst = answer[s_idx:e_idx]
    segs = [seg.strip() for seg in folded_asst.split("[...]") if seg.strip()]
    assert verify_substring_fidelity(LONG_ASSISTANT, segs)


def test_pack_l4_context_env_switch_disables_pruner_even_under_pressure(monkeypatch):
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "0")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    evidence, selected, _user_line = _make_high_pressure_evidence(count=16)

    answer, assembly, _card = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        {},
        lambda _s: "1.0",
        count_tokens_approx,
        budget=4500,
        query="What is the hotel cost?",
    )
    assert assembly["rb10_distill_bala"]["enabled"] is False
    assert assembly["rb10_distill_bala"]["triggered"] is False
    assert assembly["rb10_distill_bala"]["skipped_reason"] == "disabled"
    assert assembly["rb10_distill_bala"]["long_assistants_folded"] == 0
    assert assembly["tokens"] <= 4500
    assert LONG_ASSISTANT in answer


def test_search_pack_wrapper_forwards_query_under_pressure(monkeypatch):
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    evidence, selected, _user_line = _make_high_pressure_evidence(count=16)
    answer, assembly, _card = _pack(
        evidence,
        selected,
        clear_card(),
        {},
        lambda _s: "1.0",
        tz_offset_minutes=480,
        query="hotel cost and confirmation code",
    )
    assert assembly["rb10_distill_bala"]["triggered"] is True
    assert assembly["rb10_distill_bala"]["long_assistants_folded"] >= 1
    assert assembly["tokens"] <= 4500
    assert "[...]" in answer
    rt = assembly["runtime_trace"]
    assert isinstance(rt["reme_commit"], str) and len(rt["reme_commit"]) >= 7
    assert rt["rb10_enabled"] is True
    assert rt["rb10_triggered"] is True
    assert rt["skipped_reason"] is None
    assert rt["memory_tokens"] == assembly["tokens"]
    assert isinstance(rt["evicted_count"], int) and rt["evicted_count"] >= 0
    assert rt["folded_blocks"] == assembly["rb10_distill_bala"]["long_assistants_folded"]
    assert rt["saved_tokens"] == assembly["rb10_distill_bala"]["saved_tokens"]
    assert rt["fallback_error"] is None


def test_runtime_trace_and_fallback_error_recorded_on_fold_exception(monkeypatch):
    """When RB-10.1 fold raises an exception, pack_l4_context falls back cleanly and records fallback_error."""
    import reme.twinwake.rb_v10_distill_bala as rb10_mod

    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    monkeypatch.setenv("REME_TWINWAKE_V11_KNAPSACK", "0")
    evidence, selected, _user_line = _make_high_pressure_evidence(count=16)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated_fold_failure")

    monkeypatch.setattr(rb10_mod, "fold_transcript_assistants", _boom)

    answer, assembly, _card = pack_l4_context(
        evidence,
        selected,
        clear_card(),
        {},
        lambda _s: "1.0",
        count_tokens_approx,
        budget=4500,
        query="What is the hotel cost?",
    )
    stats = assembly["rb10_distill_bala"]
    assert stats["enabled"] is True
    assert stats["triggered"] is True
    assert stats["fallback_count"] >= 1
    assert stats["fallback_error"] == "RuntimeError: simulated_fold_failure"
    assert stats["long_assistants_folded"] == 0
    rt = assembly["runtime_trace"]
    assert rt["fallback_error"] == "RuntimeError: simulated_fold_failure"
    assert rt["rb10_triggered"] is True
    assert rt["folded_blocks"] == 0
    assert assembly["tokens"] <= 4500
    assert LONG_ASSISTANT in answer
