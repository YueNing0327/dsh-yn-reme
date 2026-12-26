"""Time-based retrieval from an already authorized history prefix."""
from datetime import datetime, timedelta

import pytest

from reme.twinwake.steno_v3.due_time_index import DueTimeIndex, apply_due_time_boost


DAY = "2026-04-20T12:00:00+08:00"
START = "2026-04-19T11:00:00+08:00"


def _record(key, text, timestamp=START, **extra):
    return dict(id=key, turn=1, timestamp=timestamp, user=text, **extra)


def _index(*rows):
    index = DueTimeIndex()
    index.ingest_records(rows)
    return index


@pytest.mark.parametrize("clock", [None, "", "not a timestamp"])
def test_no_clock_no_synthetic_reminder(clock):
    index = _index(_record("reminder", "提醒我明天交房租。"))
    assert apply_due_time_boost(index, "明天", clock, {"query": 2.0}) == ({"query": 2.0}, {})


@pytest.mark.parametrize("timestamp", [None, "", "2026-04-19-invalid"])
def test_missing_or_malformed_record_time(timestamp):
    index = _index(_record("note", "提醒我明天去洗牙。", timestamp))
    assert apply_due_time_boost(index, "你好", DAY, {}) == ({}, {})


@pytest.mark.parametrize(
    "text",
    [
        "如果我拿到驾照，提醒我去看二手车。",
        "我今天想喝奶茶。",
        "明天可能会下雨。",
        "I worked for 30 minutes today.",
    ],
)
def test_condition_chitchat_and_elapsed_duration_are_not_due(text):
    scores = {"doc": 3.5}
    index = _index(_record("note", text))
    assert apply_due_time_boost(index, "我拿到驾照了", DAY, scores) == (scores, {})


def test_promote_existing_and_new_records_against_the_same_peak():
    records = [_record(f"memo/{i}", f"提醒我明天提交文档{i}。") for i in range(4)]
    index = _index(*reversed(records))
    original = {"memo/1": 0.2, "other": 3.0}
    ranked, clues = apply_due_time_boost(index, "你好", DAY, original)
    assert original == {"memo/1": 0.2, "other": 3.0}
    assert ranked == {"other": 3.0, "memo/0": 3.50, "memo/1": 3.49, "memo/2": 3.48}
    assert list(clues) == ["memo/0", "memo/1", "memo/2"]
    assert clues["memo/0"] == "[2026-04-20 (今日事项)] 提醒我明天提交文档0"
    assert all("date_clue_text" not in record for record in records)


def test_local_calendar_day_not_utc_and_no_past_replay():
    index = _index(_record("check", "Remind me to file taxes on April 20, 2026."))
    scores, clues = apply_due_time_boost(index, "hello", "2026-04-20T00:01:00+08:00", {})
    assert scores == {"check": 1.5}
    assert "今日事项" in clues["check"]
    assert apply_due_time_boost(index, "hello", "2026-04-21T00:01:00+08:00", {}) == ({}, {})


@pytest.mark.parametrize("minutes, expected", [(-31, False), (-30, True), (0, True), (15, True), (16, False)])
def test_minute_window_boundaries(minutes, expected):
    index = _index(_record("call", "Remind me to call in 45 minutes.", "2026-04-20T11:15:00+08:00"))
    now = datetime.fromisoformat(DAY) + timedelta(minutes=minutes)
    scores, clues = apply_due_time_boost(index, "hello", now, {})
    assert bool(scores) is expected
    if expected:
        assert clues["call"].startswith("[2026-04-20T12:00 (定时提醒/")


def test_upcoming_conflict_requires_date_in_query():
    index = _index(_record("check", "提醒我2026-04-21去医院复查。"))
    assert apply_due_time_boost(index, "你好", DAY, {}) == ({}, {})
    ranked, clues = apply_due_time_boost(index, "明天有空吗？", DAY, {})
    assert ranked == {"check": 1.5}
    assert clues["check"] == "[2026-04-21 (日程冲突线索)] 提醒我2026-04-21去医院复查"


def test_revoked_and_future_record_do_not_trigger():
    index = _index(
        _record("gone", "提醒我明天交房租。", revoked=True),
        _record("later", "提醒我10分钟后去取外卖。", "2026-04-20T12:05:00+08:00"),
    )
    assert apply_due_time_boost(index, "你好", DAY, {}) == ({}, {})


@pytest.mark.parametrize("cancel", ["医院复查安排已经取消。", "医院复查已完成。"])
def test_invalidate_previous_reminder_by_topic(cancel):
    index = _index(
        _record("old", "提醒我2026-04-20去医院复查。"),
        _record("new", cancel, "2026-04-19T14:00:00+08:00"),
    )
    assert apply_due_time_boost(index, "你好", DAY, {}) == ({}, {})


def test_reschedule_explicit_reference_in_chronological_order():
    old = _record("old", "提醒我2026-04-20去医院复查。")
    new = _record("new", "预约改到2026-04-21。", "2026-04-19T14:00:00+08:00", supersedes_ids=["old"])
    index = _index(new, old)
    assert apply_due_time_boost(index, "你好", DAY, {}) == ({}, {})
    scores, clues = apply_due_time_boost(index, "你好", "2026-04-21T09:00:00+08:00", {})
    assert scores == {"new": 1.5}
    assert "今日事项" in clues["new"]


def test_distress_suppresses_unsolicited_reminders():
    index = _index(_record("check", "提醒我明天去洗牙。"))
    assert apply_due_time_boost(index, "今天很难受", DAY, {}) == ({}, {})


@pytest.mark.parametrize(
    "timestamp,flag",
    [("2026-04-19", False), ("2026-04-19T00:00:00+08:00", True)],
)
def test_day_only_entries_cannot_start_a_countdown_at_an_invented_midnight(timestamp, flag):
    index = _index(
        _record("timer", "提醒我30分钟后给花浇水。", timestamp, date_only=flag),
        _record("schedule", "提醒我明天交房租。", timestamp, date_only=flag),
    )
    assert apply_due_time_boost(index, "你好", "2026-04-19T00:30:00Z", {}) == ({}, {})
    assert apply_due_time_boost(index, "你好", "2026-04-19T00:30:00+08:00", {}) == ({}, {})
    scores, clues = apply_due_time_boost(index, "你好", DAY, {})
    assert scores == {"schedule": 1.5}
    assert "今日事项" in clues["schedule"]
