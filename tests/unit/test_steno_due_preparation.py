"""A1 preparation must never replay a permission decision, answer, or previous edit."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from reme.twinwake.steno_v3 import due_time_index
from reme.twinwake.steno_v3.due_runtime import DueSnapshotCache
from reme.twinwake.steno_v3.l0_auth import build_authorized_view

ZONE = timezone(timedelta(hours=8))
NOW = datetime(2026, 4, 20, 10, tzinfo=ZONE)
RENT = dict(id="rent", path="daily/2026-04-19.md", text="提醒我明天交房租。", turn=1)
CANCEL = dict(
    id="edit", path="edit.md", timestamp="2026-04-20T09:21:00+08:00",
    text="变更", five4_op="cancel", five4_target="rent", turn=2,
)


def _view(rows, now=NOW, **kwargs):
    return build_authorized_view(raw_records=rows, query="hello", now=now, **kwargs)


def _hits(cache, rows, now=NOW, **kwargs):
    index = cache.get(_view(rows, now, **kwargs), now, "daily")
    return [(entry.record_id, entry.version) for entry, _ in index.query(now)]


def test_prepare_has_no_membership_and_replays_only_l0_rows():
    cache = DueSnapshotCache()
    rows = [CANCEL, RENT, dict(RENT, id="secret", secret=True), dict(RENT, id="revoked", revoked=True)]
    cache.prepare(rows, ZONE, "daily")
    assert cache._index is None and cache._key is None
    with patch.object(due_time_index, "_resolve_dates_extended", side_effect=AssertionError("reparsed row")):
        assert _hits(cache, rows) == []
        for scope in (dict(revoked_ids=["edit"]), dict(allowed_paths=[RENT["path"]]), dict(cutoff_turn=1)):
            assert _hits(cache, rows, **scope) == [("rent", 1)]
        assert _hits(cache, rows, NOW - timedelta(hours=1)) == [("rent", 1)]
        assert _hits(cache, rows) == []
    # An earlier caller's cutoff cannot reuse a cancellation from later in the same day.
    earlier = NOW - timedelta(hours=1)
    assert cache.get(_view(rows), earlier, "daily").query(earlier)[0][0].record_id == "rent"


def test_replay_resolves_new_targets_versions_and_mutable_status_per_snapshot():
    cache = DueSnapshotCache()
    one = dict(RENT, id="one", text="Dentist appointment tomorrow.")
    two = dict(RENT, id="two", text="Doctor exam tomorrow.")
    moved = dict(
        id="moved", timestamp="2026-04-19T12:00:00+08:00", user="Flight schedule tomorrow.",
        supersedes_ids=["one"], five4_op="update",
    )
    cache.prepare([one, two, moved], ZONE, "daily")
    assert _hits(cache, [moved, one, two]) == [("moved", 2), ("two", 1)]
    assert _hits(cache, [dict(moved, supersedes_ids=["two"]), one, two]) == [("moved", 2), ("one", 1)]
    assert _hits(cache, [moved]) == [("moved", 1)]
    assert _hits(cache, [one, two]) == [("one", 1), ("two", 1)]


def test_changed_metadata_text_and_clock_do_not_reuse_wrong_template():
    cache = DueSnapshotCache()
    stamp = "2026-04-19T01:15:00+08:00"
    row = dict(RENT, user=RENT["text"], timestamp=stamp, source_version="same")
    cache.prepare([row], ZONE, "daily")
    assert _hits(cache, [row]) == [("rent", 1)]
    # In UTC the event was recorded on April 18, so "tomorrow" is not April 20.
    assert _hits(cache, [row], NOW.astimezone(timezone.utc)) == []
    assert _hits(cache, [dict(row, user="普通记录")]) == []
    assert _hits(cache, [dict(row, five4_op="cancel")]) == []
    assert _hits(cache, [dict(row, is_daily_index=True)]) == []
    assert _hits(cache, [row]) == [("rent", 1)]


def test_calendar_day_does_not_turn_into_minute_clock():
    cache = DueSnapshotCache()
    day = dict(RENT, timestamp="2026-04-19T00:00:00+08:00", text="提醒我30分钟后去取件。")
    no_clock = dict(day, extra={"_path_date": True})
    now = datetime(2026, 4, 19, 0, 30, tzinfo=ZONE)
    cache.prepare([no_clock], ZONE, "daily")
    assert _hits(cache, [day], now) == [("rent", 1)]
    assert _hits(cache, [no_clock], now) == []


def test_preparation_is_bounded_per_store_and_singleflight_with_live_get():
    cache = DueSnapshotCache()
    other = DueSnapshotCache()
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(cache.prepare, [RENT], ZONE, "daily") for _ in range(3)]
        assert executor.submit(_hits, cache, [RENT]).result(timeout=5) == [("rent", 1)]
        for future in futures:
            future.result(timeout=5)
    info = cache._parser._memo.cache_info()
    assert info.misses == 1 and info.hits == 3 and info.maxsize and info.currsize == 1
    assert other._parser._memo.cache_info().currsize == 0


def test_prepare_failure_does_not_poison_next_build():
    cache = DueSnapshotCache()
    with patch.object(due_time_index, "_resolve_dates_extended", side_effect=RuntimeError("failed parser")):
        with pytest.raises(RuntimeError, match="failed parser"):
            cache.prepare([RENT], ZONE, "daily")
    assert _hits(cache, [RENT]) == [("rent", 1)]


def test_plain_diary_does_not_pay_for_full_text_date_extraction():
    with patch.object(due_time_index, "_resolve_dates_extended", side_effect=AssertionError("unneeded work")):
        assert _hits(DueSnapshotCache(), [dict(RENT, text="今天风和日丽。")]) == []
