"""Desktop note metadata and role boundaries at the Steno v3 adapter."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from reme.twinwake.projection import Evidence
from reme.twinwake.steno_v3.five4_engine import match_user_interaction_rule
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.l1_channels import build_verbatim_channel
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records, run_reme_with_steno_v3

NOW = datetime(2026, 4, 20, 12, tzinfo=timezone.utc)
RULE = "以后我说“起飞”的时候，你要提醒我带好护照。"


def _note(path="digest/memo.md", text=RULE, speaker=None, **meta):
    source = {"path": path, "utterances": [{"speaker": speaker, "text": text}]}
    return Evidence(SimpleNamespace(metadata=meta), source, text, None, None)


def _view(**notes):
    return build_authorized_view(query="起飞", raw_records=evidence_map_to_records(notes), now=NOW)


def test_unsigned_note_rules_without_fabricating_a_user_quote():
    view = _view(note=_note())
    assert not view.records[0].user_text
    assert match_user_interaction_rule(view.records[0], view.query)
    assert [it.text for it in build_verbatim_channel(view)] == [RULE]
    receipt = run_reme_with_steno_v3(query=view.query, evidence_map={"note": _note()}, now=NOW)
    assert RULE in receipt.text and "用户：" not in receipt.text and "[user" not in receipt.text


@pytest.mark.parametrize("role", ["assistant", "system", None, "user"])
def test_session_rule_only_matches_explicit_user(role):
    view = _view(turn=_note("session/dialog/s.jsonl", speaker=role))
    assert match_user_interaction_rule(view.records[0], view.query) is (role == "user")
    assert bool(build_verbatim_channel(view)) is (role == "user")


@pytest.mark.parametrize("role", [None, "assistant"])
def test_note_claims_are_not_assistant_claims(role):
    first = "上周我去杭州西湖旅游了"
    second = "我从来没有去过杭州西湖"
    evidence = {"a": _note("digest/a.md", first), "b": _note("digest/b.md", second, role)}
    receipt = run_reme_with_steno_v3(query="我有没有去过杭州？", evidence_map=evidence, now=NOW)
    assert first in receipt.text and second in receipt.text
    assert ("Potential Self-Contradiction" in receipt.text) is (role is None)
    if role is None:
        assert receipt.text.count(first) == receipt.text.count(second) == 2

def test_note_time_entities_and_session():
    times = dict(timestamp="2026-04-18T09:00:00Z", known_at="2026-04-19T07:00:00Z")
    note = _note("daily/2026-04-17/a.md", entities=["A", "B"], entity_keys=["C", "A"], session_id="s1", **times)
    (record,) = _view(note=note).records
    assert record.timestamp == times["timestamp"] and record.known_at == times["known_at"]
    assert record.session_id == "s1" and record.entity_keys == ("C", "A", "B")
    assert _view(note=_note(known_at=NOW)).records[0].timestamp == NOW.isoformat()
    assert _view(note=_note("digest/2026-04-17-a.md")).records[0].timestamp == "2026-04-17T00:00:00+00:00"
    assert _view(note=_note("daily/2026-02-30.md")).records[0].timestamp is None


def test_l0_filters_metadata_and_future_path_dates():
    rejected = _view(
        a=_note(revoked=True),
        b=_note(secret=True),
        c=_note(_REVOKED=True, revoked=False),
        d=_note(_SECRET=True, secret=False),
        e=_note(timestamp="2026-04-17", known_at="2026-04-20T14:00:00Z"),
        f=_note("daily/2026-04-21/note.md"),
        g=_note(timestamp=NOW, known_at="2026-04-20T14:00:00-bad-offset"),
        h=_note(timestamp=10**200),
    )
    assert not rejected.records
    assert rejected.rejected_by_l0 == {
        "a": "revoked",
        "b": "secret_blocked",
        "c": "revoked",
        "d": "secret_blocked",
        "e": "future_known_at",
        "f": "future_timestamp",
        "g": "invalid_known_at",
        "h": "invalid_timestamp",
    }


def test_path_day_preserves_local_midnight_and_no_synthetic_countdown():
    from reme.twinwake.steno_v3.due_runtime import DueRequest, DueSnapshotCache

    now = datetime.fromisoformat("2026-04-20T00:30:00+08:00")
    evidence = {
        "timer": _note("daily/2026-04-20/t.md", "提醒我30分钟后给花浇水。"),
        "past": _note("daily/2026-04-19/p.md", "提醒我明天交房租。"),
        "other": _note("digest/2026-04-19.md", "提醒我明天交电费。"),
    }
    req = DueRequest(DueSnapshotCache(), now, "daily")
    result = run_reme_with_steno_v3(query="hello", evidence_map=evidence, now=now, due_request=req)
    assert result.trace.l0_admitted == 3
    assert req.hits == {"past"}


def test_inferred_note_date_is_not_an_independent_retrieval_hit():
    memo = "提醒我明天交房租。"
    notes = {"a": _note(text="Project Alpha latency"), "b": _note("daily/2026-04-19.md", memo)}
    unrelated = run_reme_with_steno_v3(query="Project Alpha", evidence_map=notes, now=NOW)
    assert memo not in unrelated.text and "今日事项" not in unrelated.text
    related = run_reme_with_steno_v3(query="房租", evidence_map=notes, now=NOW)
    assert memo in related.text and "今日事项" in related.text


def test_no_vector_tail_or_inferred_event_for_an_unrelated_turn():
    notes = {"a": _note(text="Project Alpha"), "b": _note("session/dialog/s.jsonl", "已完成交接", "user")}
    result = run_reme_with_steno_v3(
        query="Project Alpha", evidence_map=notes, now=NOW, precomputed_vec_scores={"a": 1.0}
    )
    assert "已完成交接" not in result.text


def test_declared_note_status_is_still_an_explicit_event():
    notes = {"a": _note(text="Project Alpha"), "b": _note("digest/b.md", "交接记录", status="cancelled")}
    result = run_reme_with_steno_v3(query="Project Alpha", evidence_map=notes, now=NOW)
    assert "cancelled" in result.text and "交接记录" in result.text


def test_mixed_speakers_and_reauthorization_after_metadata_change():
    note = _note(path="session/dialog/t.jsonl", speaker="user")
    note.source["utterances"] += [
        {"speaker": "assistant", "text": "Confirmed."},
        {"speaker": None, "text": "Unattributed."},
        {"speaker": "user", "text": "Thanks."},
    ]
    (record,) = _view(note=note).records
    assert record.user_text == RULE + "\nThanks."
    assert record.assistant_text == "Confirmed."
    assert record.raw_text == RULE + "\nConfirmed.\nUnattributed.\nThanks."
    note.chunk.metadata["revoked"] = True
    assert _view(note=note).rejected_by_l0 == {"note": "revoked"}
