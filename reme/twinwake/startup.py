"""Optional, application-owned HTTP startup work. Never execute a synthetic search."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile

from ..utils.async_utils import complete_in_thread


def _slot():
    """Try two process slots without blocking a thread. OS releases locks even on process death."""
    for i in range(2):
        path = Path(tempfile.gettempdir()) / f"steno-index-warmup-{i}.lock"
        if path.is_symlink():
            raise ValueError("Unexpected warmup lock")
        handle = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            handle.close()
    return None


def _prime_terms(records):
    from .steno_v3.five4_engine import _text_has_cancel_cue
    from .steno_v3.l0_auth import compute_source_version, normalize_path
    from .steno_v3.l1_channels import _document_terms

    for row in records:
        rid = row["id"].strip()
        user, assistant, raw = row["user"].strip(), row["assistant"].strip(), row["text"].strip()
        version = compute_source_version(rid, normalize_path(row["path"]), user, assistant, raw)
        entities = " ".join(e.strip() for e in row["entity_keys"] if e.strip())
        _document_terms(rid, version, user or raw, entities, assistant[:900])
        _text_has_cancel_cue(version, user or raw)


def _prepare_tracks(evidence, dimensions):
    from .nextgen_v12.multipath_recall import _PreparedTracks
    from .nextgen_v12.v12_bridge import (
        _coerce_finite_vec_fast, _extract_path_date_utc, _extract_turn_texts, _to_utc,
    )

    # No eligibility or clamping. For undated documents guess the calendar bucket only;
    # a different day, subset, ordering or vector on the live path invalidates the entire seed.
    today = datetime.now(timezone.utc).date()
    ceiling = datetime.max.replace(tzinfo=timezone.utc)
    turns = []
    vectors = [] if dimensions else None
    for tid, entry in enumerate(evidence.values(), 1):
        stamp = entry.first_time or entry.last_time or _extract_path_date_utc(entry.source["path"], ceiling)
        day = (_to_utc(stamp).date() if stamp else today).isoformat()
        user, assistant = _extract_turn_texts(entry)
        turns.append(dict(id=tid, user=user, assistant=assistant, date=day, spoken_at=day))
        if vectors is not None:
            vector = _coerce_finite_vec_fast(entry.chunk.embedding, dimensions)
            if vector is None:
                vectors = None
            else:
                vectors.append(vector)
    if vectors is not None:
        import numpy as np

        vectors = np.asarray(vectors, dtype=np.float64)
    return _PreparedTracks(turns, vectors)


def _capture(store):
    """Called under maintenance; no mutable store dictionary escapes to the long build."""
    store._require_readable_index()
    store._get_or_build_vector_matrix_cache()
    return [c.model_copy() for c in store.file_chunks.values()], store.embedding_dimensions


class StartupWarmup:
    """One shielded flight per store. Foreground work never queues behind unrelated stores."""

    def __init__(self, store, config, ready, logger):
        self.store = store
        self.config = config
        self.logger = logger
        self.ready = ready
        self.demand = asyncio.Event()
        self.tracks = None
        self.generation = None
        self.task = asyncio.create_task(self._run(), name="steno.startup_warmup")

    async def join(self):
        self.ready.set()
        self.demand.set()
        try:
            await asyncio.shield(self.task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or not self.task.cancelled():
                raise

    async def _run(self):
        slot = None
        try:
            await self.ready.wait()
            while not self.demand.is_set():
                slot = _slot()
                if slot is not None:
                    break
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.demand.wait(), 0.1)
            async with self.store._maintenance_guard():
                self.generation = self.store._mutation_generation
                chunks, dimensions = await complete_in_thread(_capture, self.store)
            if chunks:
                await complete_in_thread(self._build, chunks, dimensions)
            if self.generation != self.store._mutation_generation:
                self.tracks = None
            return True
        except Exception as exc:
            # Never log record text, paths, provider details or a traceback.
            self.logger.warning(f"Steno startup warmup skipped: {type(exc).__name__}")
            return False
        finally:
            if slot is not None:
                slot.close()

    def _build(self, chunks, dimensions):
        from .search import _MAX_UTC, _project_chunks_cached, _without_daily_auto_rows
        from .steno_v3.due_runtime import DueSnapshotCache, due_enabled
        from .steno_v3.reme_adapter import evidence_map_to_records, is_steno_v3_r4_enabled

        daily_dir = self.config.daily_dir or "daily"
        matched = _without_daily_auto_rows(chunks, chunks, daily_dir)
        evidence, _ = _project_chunks_cached(
            matched, session_dir=self.config.session_dir, visibility=None, now=_MAX_UTC,
        )
        if not evidence:
            return
        if is_steno_v3_r4_enabled():
            from .steno_v3.debiased_reranker import get_default_r4_scorer

            get_default_r4_scorer()
            self.tracks = _prepare_tracks(evidence, dimensions)
        zone = datetime.now().astimezone().tzinfo
        rows = evidence_map_to_records(evidence, calendar_zone=zone)
        _prime_terms(rows)
        if due_enabled():
            cache = DueSnapshotCache()
            cache.prepare(rows, zone, daily_dir)
            setattr(self.store, "__steno_due_cache", cache)


async def _listener_ready(service, ready):
    """ASGI lifespan precedes Uvicorn bind. A real job or a local TCP accept proves readiness."""
    host = {"0.0.0.0": "127.0.0.1", "::": "::1", "localhost": "127.0.0.1"}.get(service.host, service.host)
    if host not in ("127.0.0.1", "::1") or not service.port:
        return  # For embedded/non-loopback deployments the first served job signals readiness.
    while not ready.is_set():
        await asyncio.sleep(0.2)
        if ready.is_set():
            return
        try:
            _, writer = await asyncio.open_connection(host, service.port)
        except OSError:
            continue
        writer.close()
        ready.set()
        return


@asynccontextmanager
async def http_warmup(service, app):
    if os.getenv("STENO_STARTUP_WARMUP", "1").strip().lower() in {"0", "false", "no", "off"}:
        yield
        return
    if os.getenv("REME_STENO_V3", "1").strip().lower() in {"0", "false", "no", "off"}:
        yield
        return
    from ..components.file_store.local_file_store import LocalFileStore

    context = getattr(app, "context", None)
    store = getattr(context, "components", {}).get("file_store", {}).get("default")
    job = getattr(context, "jobs", {}).get("search")
    if (
        not isinstance(store, LocalFileStore) or not job or not job.enabled or not job.enable_serve
        or (service.jobs is not None and "search" not in service.jobs)
    ):
        yield
        return
    ready = service._steno_ready = asyncio.Event()
    warm = StartupWarmup(store, app.config, ready, service.logger)
    setattr(store, "__steno_warmup", warm)
    listener = asyncio.create_task(_listener_ready(service, ready))
    try:
        yield
    finally:
        listener.cancel()
        warm.task.cancel()
        await asyncio.gather(listener, warm.task, return_exceptions=True)
        delattr(store, "__steno_warmup")
        service._steno_ready = None
