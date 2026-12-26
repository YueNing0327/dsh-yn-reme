"""HTTP warmup lifecycle, singleflight and strict live-snapshot adoption."""

import asyncio
from datetime import datetime, timezone
import logging
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
import pytest_asyncio

from reme.components.file_store import LocalFileStore
from reme.components.job import BaseJob
from reme.config import resolve_app_config
from reme.core.context import ApplicationContext
from reme.enumeration import ComponentEnum
from reme.schema import FileChunk, FileNode
from reme.twinwake import startup, Visibility, configure
from reme.twinwake.nextgen_v12 import multipath_recall as recall, v12_bridge
from reme.twinwake.steno_v3 import l1_channels


@pytest_asyncio.fixture
async def worker(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("STENO_STARTUP_WARMUP", "REME_STENO_V3", "REME_STENO_V3_R4", "STENO_DUE_INDEX_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(startup.tempfile, "gettempdir", lambda: str(tmp_path))
    v12_bridge.clear_v12_snapshot_cache()
    l1_channels.clear_bm25f_doc_cache()
    defaults = resolve_app_config(log_config=False)
    ctx = ApplicationContext(workspace_dir=str(tmp_path), jobs=defaults["jobs"])
    store = LocalFileStore(name="default", embedding_store="")
    ctx.components = {ComponentEnum.FILE_STORE: {"default": store}}
    job = BaseJob(name="search", app_context=ctx, **defaults["jobs"]["search"])
    ctx.jobs["search"] = job
    service = SimpleNamespace(host="127.0.0.1", port=0, logger=logging.getLogger(__name__), jobs=None)
    async with store, job:
        for day, text in [("01", "alpha winter"), ("02", "alpha spring")]:
            path = f"daily/2025-01-{day}/example.md"
            chunk = FileChunk(path=path, text=text, start_line=1, end_line=1).set_hash_id()
            await store.upsert([(FileNode(path=path, st_mtime=1, chunk_ids=[chunk.id]), [chunk])])
        yield service, SimpleNamespace(context=ctx, config=ctx.app_config), store, job
    v12_bridge.clear_v12_snapshot_cache()
    l1_channels.clear_bm25f_doc_cache()


@pytest.mark.asyncio
async def test_wait_for_http_then_join_once_and_scope_each_view(worker, monkeypatch):
    service, app, store, job = worker
    entered, release = Event(), Event()
    calls = []
    build = recall._build_tracks

    def hold(turns, *args):
        calls.append(len(turns))
        entered.set()
        assert release.wait(10)
        return build(turns, *args)

    monkeypatch.setattr(recall, "_build_tracks", hold)
    async with startup.http_warmup(service, app):
        warm = store.__steno_warmup
        await asyncio.sleep(0)
        assert not entered.is_set()
        service._steno_ready.set()
        assert await asyncio.to_thread(entered.wait, 5)
        try:
            # The expensive phase neither holds the store nor runs on the event loop.
            async with asyncio.timeout(2):
                async with store._maintenance_guard():
                    store._require_readable_index()
            caller = asyncio.create_task(warm.join())
            searches = [asyncio.create_task(job(query="alpha")) for _ in range(3)]
            await asyncio.sleep(0.02)
            assert not warm.task.done() and all(not task.done() for task in searches)
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
            assert not warm.task.cancelled()
            assert v12_bridge.get_v12_snapshot_cache_stats()["size"] == 0
        finally:
            release.set()
        responses = await asyncio.wait_for(asyncio.gather(*searches), 10)
        assert warm.task.result() and calls == [2]
        assert all(r.success and r.metadata["runtime_trace"]["r4_reranker_active"] for r in responses)
        assert len({r.answer for r in responses}) == 1 and "spring" in responses[0].answer
        assert l1_channels.get_bm25f_doc_cache_stats()["misses"] == 2
        visible = frozenset({"daily/2025-01-01/example.md"})
        configure(app, visibility=Visibility(datetime(2025, 1, 3, tzinfo=timezone.utc), paths=visible))
        restricted = await job(query="alpha")
        assert restricted.success and "spring" not in restricted.answer and "winter" in restricted.answer
        assert calls == [2, 1]
    assert not hasattr(store, "__steno_warmup")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["failed", "cancelled", "disabled", "queued"])
async def test_optional_work_cannot_poison_search(worker, monkeypatch, mode, caplog):
    service, app, store, job = worker
    if mode == "disabled":
        monkeypatch.setenv("STENO_STARTUP_WARMUP", "0")
    if mode == "failed":
        def fail(*args):
            raise RuntimeError("sensitive detail")

        monkeypatch.setattr(startup, "_capture", fail)
    if mode == "queued":
        monkeypatch.setattr(startup, "_slot", lambda: None)
    async with startup.http_warmup(service, app):
        warm = getattr(store, "__steno_warmup", None)
        assert (warm is None) == (mode == "disabled")
        if mode == "cancelled":
            warm.task.cancel()
            await warm.join()
        if mode == "queued":
            service._steno_ready.set()
            await asyncio.sleep(0.02)
            assert not warm.task.done()
        result = await asyncio.wait_for(job(query="alpha"), 10)
        assert result.success and "winter" in result.answer and result.metadata["runtime_trace"]["r4_reranker_active"]
        if mode == "failed":
            assert warm.task.result() is False and "sensitive detail" not in caplog.text
        if mode == "queued":
            assert warm.task.result() is True


@pytest.mark.asyncio
async def test_cancel_during_build_drains_thread_before_close(worker, monkeypatch):
    service, app, store, _ = worker
    entered, release, finished = Event(), Event(), Event()

    def pause(*args):
        entered.set()
        assert release.wait(5)
        finished.set()

    monkeypatch.setattr(startup.StartupWarmup, "_build", pause)
    async with startup.http_warmup(service, app):
        warm = store.__steno_warmup
        service._steno_ready.set()
        assert await asyncio.to_thread(entered.wait, 3)
        warm.task.cancel()
        joining = asyncio.create_task(warm.join())
        await asyncio.sleep(0.01)
        assert not joining.done()
        release.set()
        await asyncio.wait_for(joining, 2)
        assert finished.is_set() and warm.task.cancelled()


def test_prepared_tracks_cannot_replace_live_eligibility_or_changed_vectors():
    at = "2026-01-01T00:00:00Z"
    turns = [
        dict(id=i, user="alpha", assistant="", date=at[:10], spoken_at=at, known_at=at, authorized=True)
        for i in (1, 2)
    ]
    vectors = np.eye(2)
    seed = recall._PreparedTracks(turns, vectors)
    token = recall._prepared_tracks.set(seed)
    try:
        def snapshot(rows, data=vectors):
            return recall.MultiPathRecallIndex.from_visible_subset(rows, data, [0, 1], now_str=at)

        assert snapshot(turns).bm25f is seed.tracks[0]
        assert snapshot(turns, vectors[::-1]).bm25f is not seed.tracks[0]
        for update in (dict(authorized=False), dict(known_at="2026-01-01T00:00:00.000000001Z")):
            view = snapshot([turns[0], {**turns[1], **update}])
            assert view.turn_ids == [1] and view.bm25f is not seed.tracks[0]
        for update in (dict(date="2025-01-01"), dict(user="changed"), dict(session="other")):
            assert snapshot([turns[0], {**turns[1], **update}]).bm25f is not seed.tracks[0]
    finally:
        recall._prepared_tracks.reset(token)


def test_full_view_only_skips_unused_signature_and_rechecks_earlier_cutoff(monkeypatch):
    first, second = "2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z"
    turns = [
        dict(id=i, user="day", spoken_at=stamp, known_at=stamp, authorized=True)
        for i, stamp in enumerate((first, second), 1)
    ]
    view = recall.MultiPathRecallIndex.from_visible_subset(turns, None, [0, 1], now_str=second)
    original = recall._snapshot_field_sig
    calls = []

    def record(value):
        calls.append(True)
        return original(value)

    monkeypatch.setattr(recall, "_snapshot_field_sig", record)
    assert view.retrieve("day", None, second).elig_global_indices == (0, 1)
    assert not calls
    assert view.retrieve("day", None, first).elig_global_indices == (0,)
    assert calls
