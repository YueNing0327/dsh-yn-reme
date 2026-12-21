"""Integration & unit tests verifying RB-10.1 (`rb_v10_distill_bala`) is live-wired in TwinWake L4 packing."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from reme.twinwake.l4_pack import clear_card, pack_l4_context
from reme.twinwake.rb_v10_distill_bala import (
    DEFAULT_WEIGHTS_PATH,
    count_tokens_approx,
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


def _make_evidence():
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


def test_rb10_weights_present_and_compact():
    assert DEFAULT_WEIGHTS_PATH.is_file()
    assert DEFAULT_WEIGHTS_PATH.stat().st_size <= 50 * 1024


def test_pack_l4_context_live_wires_rb10_pruner_and_preserves_invariants(monkeypatch):
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    evidence, user_line, orig_body = _make_evidence()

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
    assert stats["long_assistants_seen"] == 1
    assert stats["long_assistants_folded"] == 1
    assert stats["saved_tokens"] > 0
    assert assembly["tokens"] <= 4500

    # User lines are 100% verbatim untouched
    assert f"[user @ 2026-05-01T10:00:00+08:00] {user_line}" in answer
    assert "[user @ 2026-05-01T10:01:00+08:00] 好的" in answer
    # Temporal anchors & contract preserved
    assert "2026-05-14" in answer
    assert "May 16, 2026" in answer
    assert "【作答契约】" in answer
    # Evidence object MUST NOT be mutated in place (preserves NativeSeal fingerprint)
    assert evidence["c1"].body == orig_body

    # Verify folded assistant segment satisfies 100% exact substring fidelity
    asst_marker = "[assistant @ 2026-05-01T10:00:05+08:00] "
    s_idx = answer.index(asst_marker) + len(asst_marker)
    e_idx = answer.index("\n[user @ 2026-05-01T10:01:00+08:00]")
    folded_asst = answer[s_idx:e_idx]
    segs = [seg.strip() for seg in folded_asst.split("[...]") if seg.strip()]
    assert verify_substring_fidelity(LONG_ASSISTANT, segs)


def test_pack_l4_context_env_switch_disables_pruner(monkeypatch):
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "0")
    evidence, _user_line, _orig_body = _make_evidence()

    answer, assembly, _card = pack_l4_context(
        evidence,
        ["c1"],
        clear_card(),
        {},
        lambda _s: "1.0",
        count_tokens_approx,
        budget=4500,
        query="What is the hotel cost?",
    )
    assert assembly["rb10_distill_bala"]["enabled"] is False
    assert assembly["rb10_distill_bala"]["long_assistants_folded"] == 0
    assert LONG_ASSISTANT in answer


def test_search_pack_wrapper_forwards_query(monkeypatch):
    monkeypatch.setenv("REME_TWINWAKE_RB10_PRUNER", "1")
    evidence, _user_line, _orig_body = _make_evidence()
    answer, assembly, _card = _pack(
        evidence,
        ["c1"],
        clear_card(),
        {},
        lambda _s: "1.0",
        tz_offset_minutes=480,
        query="hotel cost and confirmation code",
    )
    assert assembly["rb10_distill_bala"]["long_assistants_folded"] == 1
    assert assembly["tokens"] <= 4500
    assert "[...]" in answer


def test_training_toolkit_zero_heavy_deps_import_and_helpers():
    from reme.twinwake.rb_v10_distill_bala.training import (
        label_teacher_xprovence as labeler,
        train_stacked_pruner as trainer,
    )

    # CLI parsers work without torch/lightgbm installed
    p1 = labeler.build_arg_parser()
    a1 = p1.parse_args(["--input", "raw.jsonl", "--output", "labeled.jsonl"])
    assert a1.input == ["raw.jsonl"]
    assert a1.output == "labeled.jsonl"

    p2 = trainer.build_arg_parser()
    a2 = p2.parse_args(["--input", "labeled.jsonl", "--output-weights", "out.json"])
    assert a2.input == ["labeled.jsonl"]
    assert a2.output_weights == "out.json"

    # Pure helper functions
    assert labeler.normalize_query("Hello, World!  123?") == "hello world 123"
    rec = labeler.prepare_sample_record(
        {"question": "Check cost?", "assistant_text": LONG_ASSISTANT}, index=0
    )
    assert rec["sample_id"] == "sample_000000"
    assert rec["domain"] == "default"
    assert len(rec["sentences"]) >= 5

    # VRAM-safe adaptive batching respects caps and token budget
    lengths = [200, 300, 600, 1000, 1600, 2500]
    order = list(range(len(lengths)))
    batches = labeler.make_vram_safe_batches(order, lengths, max_padded_tokens=8192, max_batch_size=16)
    assert [idx for b in batches for idx in b] == order
    assert batches[-1] == [5]  # >2200 tokens isolated to batch size 1

    # Zero-param rule baseline produces bounded scores
    scores = trainer.score_sentences_rule("hotel cost?", [s["text"] for s in rec["sentences"]])
    assert len(scores) == len(rec["sentences"])
    assert all(0.0 <= s <= 1.0 for s in scores)


def test_rb10_package_has_no_hardcoded_local_paths():
    pkg_dir = DEFAULT_WEIGHTS_PATH.parent.parent
    forbidden = ("C:\\Users\\", "D:\\", "E:\\", "F:\\", "/Users/", "/home/")
    for path in pkg_dir.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".md"}:
            text = path.read_text(encoding="utf-8")
            for token in forbidden:
                assert token not in text, f"Forbidden path token {token!r} found in {path}"

