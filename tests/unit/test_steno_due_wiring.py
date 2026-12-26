"""End-to-end due retrieval checks on isolated, authorized Steno views."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from reme.twinwake.projection import Evidence
from reme.twinwake.steno_v3 import due_runtime
from reme.twinwake.steno_v3.due_runtime import DueRequest, DueSnapshotCache, daily_date
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.reme_adapter import run_reme_multi_with_steno_v3, run_reme_with_steno_v3


NOW = datetime.fromisoformat("2026-04-20T00:01:00+08:00")
MEMO = "提醒我明天交房租。"


def _note(path="daily/2026-04-19.md", text=MEMO, rid="rent", **metadata):
    chunk = SimpleNamespace(id=rid, path=path, metadata=metadata)
    src = {"source_id": rid, "path": path, "utterances": [{"speaker": None, "text": text}]}
    return Evidence(chunk, src, text, None, None)


def _request(cache=None):
    return DueRequest(cache or DueSnapshotCache(), NOW, "daily")


def test_calendar_stamps_are_scoped():
    assert daily_date("daily/2026-04-19/a.md", "daily").day == 19
    assert daily_date("custom/2026-04-20.md", "custom/").day == 20
    assert daily_date("daily/2026-02-30.md", "daily") is None
    assert daily_date("digest/2026-04-20.md", "daily") is None
    assert daily_date("daily/note2026-04-20.md", "daily") is None


@pytest.mark.parametrize("multi", [True, False])
def test_due_no_lexical_overlap_without_dense_and_q0_only(multi):
    evidence = {"rent": _note()}
    req = _request()
    kwargs = dict(now=NOW, evidence_map=evidence, due_request=req)
    with patch.object(req, "apply", wraps=req.apply) as spy:
        if multi:
            result = run_reme_multi_with_steno_v3(queries=["hello", "how are you"], **kwargs)
        else:
            result = run_reme_with_steno_v3(query="hello", **kwargs)
    assert spy.call_count == 1 and spy.call_args.args[1] == "hello"
    assert req.hits == {"rent"}
    assert result.commit_ok and 0 < result.final_tokens <= 4500
    assert "今日事项" in result.text and MEMO in result.text
    assert result.trace.delivered_spans[0].root_id == "rent"
    assert "date_clue_text" not in evidence["rent"].source


@pytest.mark.parametrize("multi", [False, True])
def test_unlinked_topic_cancellation_mutes_only_the_cancelled_clue(multi):
    now = datetime.fromisoformat("2026-04-20T12:00:00Z")
    req = DueRequest(DueSnapshotCache(), now, "daily")
    old = _note("digest/old.md", "提醒我2026-04-20去医院复查。", "old", timestamp="2026-04-19T11:00:00Z")
    edit = _note("digest/new.md", "医院复查安排已经取消。", "new", timestamp="2026-04-19T14:00:00Z")
    notes = {"old": old, "new": edit}

    def search(**kwargs):
        options = dict(evidence_map=notes, now=now, due_request=req, **kwargs)
        if multi:
            result = run_reme_multi_with_steno_v3(queries=["hello", "医院复查"], **options)
        else:
            result = run_reme_with_steno_v3(query="医院复查", **options)
        assert result.commit_ok
        return result.text

    history = search()
    assert not req.hits
    assert old.body in history and edit.body in history and "已取消" in history
    assert "今日事项" not in history

    # A different valid reminder must survive, without reviving the old one.
    notes["call"] = _note(
        "digest/call.md", "Remind me to call in 45 minutes.", "call", timestamp="2026-04-20T11:25:00Z"
    )
    clues = search().split("【今日事项线索】", 1)[1]
    assert req.hits == {"call"}
    assert "约10分钟后到期" in clues and "医院复查" not in clues

    # Invalidation is scoped to the authorized snapshot, never cached on the source.
    del notes["call"]
    active = search(revoked_ids=["new"])
    assert req.hits == {"old"}
    assert "【今日事项线索】" in active and "[2026-04-20 (今日事项)]" in active


def test_clockwork_can_still_annotate_tomorrow_without_a_due_hit():
    note = _note("digest/next.md", "提醒我2026-04-21去医院复查。", "next", timestamp="2026-04-19T11:00:00Z")
    req = _request()
    result = run_reme_with_steno_v3(query="医院复查", evidence_map={"next": note}, now=NOW, due_request=req)
    assert not req.hits
    assert result.commit_ok and "[2026-04-21 (明日事项)]" in result.text


def test_undated_note_keeps_original_retrieval_and_unknown_transcript_is_not_dated():
    undated = _note("digest/x.md")
    baseline = run_reme_with_steno_v3(query="房租", now=NOW, evidence_map={"rent": undated})
    req = _request()
    actual = run_reme_with_steno_v3(query="房租", now=NOW, evidence_map={"rent": undated}, due_request=req)
    assert actual.text == baseline.text and MEMO in actual.text and not req.hits
    stamp = NOW - timedelta(days=1)
    for start in (None, stamp - timedelta(minutes=5)):
        transcript = Evidence(undated.chunk, undated.source, MEMO, start, stamp)
        req = _request()
        run_reme_with_steno_v3(query="hello", now=NOW, evidence_map={"rent": transcript}, due_request=req)
        assert not req.hits


def test_l0_and_snapshot_scope_before_due_index():
    cache = DueSnapshotCache()
    rec = dict(id="rent", user=MEMO, timestamp="2026-04-18T16:05:00+00:00", turn=2, path="p")
    kwargs = dict(query="hi", raw_records=[rec], now=NOW)
    normal = build_authorized_view(**kwargs)
    idx = cache.get(normal, NOW, "daily")
    assert idx is cache.get(build_authorized_view(**kwargs), NOW, "daily")
    req = _request(cache)
    _, ranked = req.apply(normal, "hi", {"other": 4}, {})
    assert req.hits == {"rent"} and ranked["rent"] == 4.5
    for constraints in (dict(allowed_paths=["q"]), dict(cutoff_turn=1), dict(revoked_ids=["rent"])):
        req = _request(cache)
        req.apply(build_authorized_view(**kwargs, **constraints), "hi", {}, {})
        assert not req.hits
    assert cache.get(build_authorized_view(**kwargs, domain="second"), NOW, "daily") is not idx
    rec["user"] = "ordinary note"
    req = _request(cache)
    req.apply(build_authorized_view(**kwargs), "hi", {}, {})
    assert not req.hits


def test_due_note_still_subject_to_commit_revocation():
    auth = iter((True, False))
    result = run_reme_with_steno_v3(
        query="hi",
        now=NOW,
        evidence_map={"rent": _note()},
        due_request=_request(),
        live_auth_checker=lambda *_: next(auth, False),
    )
    assert MEMO not in result.text and "今日事项" not in result.text


def test_future_journal_filter_and_rollback(monkeypatch):
    from contextlib import asynccontextmanager

    from reme.twinwake import search

    @asynccontextmanager
    async def guard():
        yield

    async def none(*args):
        return []

    notes = [_note(), _note("daily/2026-04-21.md", "future", "tomorrow"), _note("digest/free.md", "free", "free")]
    for ev in notes:
        ev.chunk.start_line = ev.chunk.end_line = 1
        ev.chunk.text = ev.body
    store = SimpleNamespace(
        _maintenance_guard=guard,
        _require_readable_index=lambda: None,
        file_chunks={ev.chunk.id: ev.chunk for ev in notes},
        keyword_index=None,
        _prepare_search_filter=lambda _: lambda _c: True,
        vector_search=none,
        keyword_search=none,
    )
    step = SimpleNamespace(file_store=store, config_value=lambda k: {"daily_dir": "daily", "session_dir": "sessions"}[k])
    settings = SimpleNamespace(visibility=None)
    monkeypatch.setattr(search, "_HistoricalPrefix", lambda *_: store)
    monkeypatch.setattr(search, "_fast_store_snapshot_signature", lambda _: "fixed")
    monkeypatch.setattr(search, "fuse_search_candidates", none)
    monkeypatch.setenv("REME_STENO_V3", "1")
    monkeypatch.delenv("STENO_DUE_INDEX_ENABLED", raising=False)
    now = datetime.now().astimezone().replace(year=2026, month=4, day=20, hour=12)

    def visible():
        return set(asyncio.run(search._scoped_retrieval(step, "hi", {}, settings, now))[0])

    assert due_runtime.due_enabled()
    assert visible() == {"rent", "free"}
    monkeypatch.setenv("STENO_DUE_INDEX_ENABLED", "0")
    assert visible() == {"rent", "free", "tomorrow"}
    monkeypatch.setenv("STENO_DUE_INDEX_ENABLED", "1")
    now += timedelta(days=1)
    assert visible() == {"rent", "free", "tomorrow"}
