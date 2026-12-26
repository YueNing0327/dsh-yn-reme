"""TwinWake in ReMe's ordinary hybrid search job."""

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
from hashlib import blake2b, sha256
import json
import os
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import settings_for
from .l4_pack import (
    clear_card as _clear_card,
    pack_l4_context,
    select_neighbors as _select_neighbors,
)
from .nextgen_v12.v12_bridge import (
    is_v12_retrieval_enabled,
    run_v12_retrieval_bridge,
)
from .steno_v3 import PipelineProfile, TOTAL_BUDGET
from .steno_v3.due_runtime import DueRequest, DueSnapshotCache, daily_date, due_enabled
from .steno_v3.l0_auth import build_authorized_view
from .steno_v3.reme_adapter import (
    describe_fusion_strategy,
    evidence_map_to_records,
    is_steno_v3_enabled,
    is_steno_v3_r4_enabled,
    resolve_steno_v3_fusion_params,
    run_reme_multi_with_steno_v3,
    run_reme_with_steno_v3,
    score_evidence_with_r4,
)
from .projection import (
    Evidence,
    _raw,
    _transcript,
    _utterance,
    _valid_path,
    chronological,
)
from .selector import SelectorCancelledError, SelectorTimeoutError, build_selector
from ..components.file_store.local_file_store import LocalFileStore
from ..components.keyword_index.bm25_index import BM25Index
from ..steps.file_io._daily_index import _NOTES_CLOSE, _NOTES_OPEN
from ..steps.index._ranking import (
    HYBRID_CANDIDATES,
    demote_daily_index_hits,
    fuse_search_candidates,
    is_daily_index_path,
)
from ..steps.index._section_budget import BUDGET, count_tokens
from ..steps.index._source_format import ALL_RETURNED_MESSAGE, NO_RESULTS_MESSAGE, is_session_path
from ..utils.files.paths import canonical_index_path

_MAX_BASE = 2 * HYBRID_CANDIDATES
_MAX_SELECTED = 12
_MAX_SELECTED_STENO_V3 = 18
_NEIGHBOR_SEEDS = 5
_MAX_APPEND = 12
_MODEL_TOKENS = 250
_SNAPSHOT_CACHE_LIMIT = 64
_SUPERSET_CACHE_LIMIT = 4
_CHUNK_PROJ_CACHE_LIMIT = 65536
_MAX_UTC = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
_UNHASHABLE = object()

# Process-wide LRU cache for per-chunk projection and content hashes.
_CHUNK_PROJ_CACHE: OrderedDict = OrderedDict()
_CHUNK_PROJ_LOCK = Lock()


def _text_digest(text: str) -> str:
    return blake2b(text.encode("utf-8", errors="replace"), digest_size=12).hexdigest()


def _source_content_hash(source: dict) -> str:
    h = blake2b(digest_size=12)
    h.update(str(source["source_id"]).encode("utf-8", errors="replace"))
    h.update(b"|")
    h.update(str(source.get("path", "")).encode("utf-8", errors="replace"))
    h.update(b"|")
    h.update(
        f"{source.get('start_line')}-{source.get('end_line')}|{source.get('turn')}|{source.get('time')}".encode("ascii")
    )
    for utt in source.get("utterances") or ():
        h.update(b"\x00")
        h.update(str(utt.get("speaker")).encode("ascii", errors="replace"))
        h.update(b":")
        h.update(str(utt.get("text", "")).encode("utf-8", errors="replace"))
    return h.hexdigest()


def _project_chunks_cached(chunks, *, session_dir, visibility, now):
    """Equivalent of projection.project() backed by a process-wide chunk LRU."""
    allowed = visibility.paths if visibility else None
    cutoff = visibility.cutoff_turn if visibility else None
    scoped = []
    for chunk in chunks:
        path = canonical_index_path(chunk.path)
        if (
            not _valid_path(path)
            or (allowed is not None and path not in allowed)
            or not 0 < chunk.start_line <= chunk.end_line
        ):
            continue
        trail = chunk.metadata.get("section_path")
        trail_key = (
            tuple(trail) if isinstance(trail, (tuple, list)) and all(isinstance(p, str) for p in trail) else None
        )
        text = chunk.text or ""
        if not text.strip():
            continue
        scoped.append((chunk, path, trail_key, text))

    evidence = {}
    source_hashes = {}
    for chunk, path, trail_key, text in scoped:
        t_dig = _text_digest(text)
        proj_key = (
            chunk.id,
            path,
            chunk.start_line,
            chunk.end_line,
            trail_key,
            t_dig,
            session_dir,
        )
        with _CHUNK_PROJ_LOCK:
            cached = _CHUNK_PROJ_CACHE.get(proj_key)
            if cached is not None:
                _CHUNK_PROJ_CACHE.move_to_end(proj_key)
        if cached is None:
            raw = _raw(chunk)
            if not raw.strip():
                cached = False
            else:
                start_time = end_time = None
                body = raw
                if is_session_path(path, session_dir):
                    utterances, body, start_time, end_time = _transcript(raw)
                else:
                    utterances = [_utterance(raw)]
                if not any(entry["text"].strip() for entry in utterances):
                    cached = False
                else:
                    source = {
                        "source_id": chunk.id,
                        "path": path,
                        "start_line": chunk.start_line,
                        "end_line": chunk.end_line,
                        "turn": None,
                        "time": start_time.isoformat() if start_time is not None and start_time == end_time else None,
                        "utterances": utterances,
                    }
                    cached = (source, body, start_time, end_time, _source_content_hash(source))
            with _CHUNK_PROJ_LOCK:
                _CHUNK_PROJ_CACHE[proj_key] = cached
                if len(_CHUNK_PROJ_CACHE) > _CHUNK_PROJ_CACHE_LIMIT:
                    _CHUNK_PROJ_CACHE.popitem(last=False)

        if not cached:
            continue
        source, body, start_time, end_time, src_hash = cached
        if end_time is not None and end_time > now:
            continue
        if visibility and allowed is None and (start_time is None or cutoff is not None):
            continue
        evidence[chunk.id] = Evidence(chunk, source, body, start_time, end_time)
        source_hashes[chunk.id] = src_hash
    return evidence, source_hashes


def _env_timeout(name: str, default: float) -> float:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        return default


class _HistoricalPrefix:
    """Reuse native retrieval on the actual as-of chunk and posting snapshot."""

    vector_search = LocalFileStore.vector_search.__wrapped__
    keyword_search = LocalFileStore.keyword_search.__wrapped__
    score_search_candidates = LocalFileStore.score_search_candidates.__wrapped__

    def __init__(self, store, evidence):
        self.file_chunks = {key: entry.chunk for key, entry in evidence.items()}
        self._get_query_embedding = store._get_query_embedding
        self._embedding_dim_matches = store._embedding_dim_matches
        original = store.keyword_index
        self.keyword_index = None
        if original is not None:
            if not isinstance(original, BM25Index):
                raise ValueError("Historical TwinWake requires the native BM25 index")
            self.keyword_index = BM25Index(k1=original.k1, b=original.b)
            self.keyword_index.tokenizer = original.tokenizer
            rows = original.shard_rows(list(self.file_chunks))
            self.keyword_index.restore_shards(1 + max((row[0] for row in rows), default=-1), rows)

    @staticmethod
    def _require_readable_index():
        pass

    @staticmethod
    def _prepare_search_filter(_):
        return lambda chunk: True


def _filter_cache_key(search_filter):
    if not search_filter:
        return None
    try:
        return json.dumps(search_filter, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    except TypeError:
        return _UNHASHABLE


def _store_snapshot_signature(store):
    chunks = store.file_chunks
    h = sha256()
    h.update(f"{len(chunks)}:{id(store.keyword_index)}:".encode("ascii"))
    for key, chunk in chunks.items():
        h.update(str(key).encode("utf-8", errors="replace"))
        h.update(b":")
        h.update(str(getattr(chunk, "path", "")).encode("utf-8", errors="replace"))
        h.update(b":")
        h.update(f"{getattr(chunk, 'start_line', '')}-{getattr(chunk, 'end_line', '')}".encode("ascii"))
        h.update(b":")
        text = getattr(chunk, "text", "") or ""
        h.update(text.encode("utf-8", errors="replace"))
        meta = getattr(chunk, "metadata", None)
        if meta:
            meta_json = json.dumps(meta, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
            h.update(b":")
            h.update(meta_json.encode("utf-8", errors="replace"))
        h.update(b"\n")
    return h.hexdigest()


def _sources_fingerprint(store_sig, ordered_sources):
    h = sha256()
    h.update(store_sig.encode("ascii"))
    h.update(f"|{len(ordered_sources)}|".encode("ascii"))
    for src in ordered_sources:
        h.update(str(src["source_id"]).encode("utf-8", errors="replace"))
        h.update(b":")
        h.update(str(src.get("turn")).encode("ascii"))
        h.update(b":")
        h.update(str(src.get("time")).encode("ascii"))
        for utt in src.get("utterances") or ():
            h.update(b"|")
            h.update(str(utt.get("speaker")).encode("ascii", errors="replace"))
            h.update(b":")
            h.update(str(utt.get("text", "")).encode("utf-8", errors="replace"))
        h.update(b"\n")
    return h.hexdigest()


def _meta_fingerprint_item(meta):
    if not meta:
        return None
    try:
        items = tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in sorted(meta.items()))
        hash(items)
        return items
    except TypeError:
        return json.dumps(meta, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def _fast_store_snapshot_signature(store):
    chunks = store.file_chunks
    n = len(chunks)
    if n <= 256:
        return _store_snapshot_signature(store)
    # Large stores (e.g. M02 per-question physical slices): avoid hashing 9MB+ text
    # on every new store instance; identity tuple captures length, object refs,
    # path, text ref/len, line intervals, and filtering-relevant metadata values.
    return (
        n,
        id(store.keyword_index),
        tuple(
            (
                key,
                id(chunk),
                getattr(chunk, "path", ""),
                id(getattr(chunk, "text", None)),
                len(getattr(chunk, "text", "") or ""),
                getattr(chunk, "start_line", None),
                getattr(chunk, "end_line", None),
                _meta_fingerprint_item(getattr(chunk, "metadata", None)),
            )
            for key, chunk in chunks.items()
        ),
    )


def _superset_cache_for(store):
    cache = getattr(store, "__twinwake_superset_cache", None)
    if cache is None:
        cache = OrderedDict()
        setattr(store, "__twinwake_superset_cache", cache)
    return cache


def _filter_projected_evidence(all_evidence, *, visibility, now):
    """Exact in-memory equivalent of projection.project()'s visibility/now filter."""
    allowed = visibility.paths if visibility else None
    cutoff = visibility.cutoff_turn if visibility else None
    evidence = {}
    extra_filtered = False
    for cid, entry in all_evidence.items():
        if allowed is not None and entry.source["path"] not in allowed:
            extra_filtered = True
            continue
        turn = entry.source["turn"]
        start_time = entry.first_time
        end_time = entry.last_time
        if (end_time is not None and end_time > now) or (cutoff is not None and turn is not None and turn > cutoff):
            continue
        if visibility and allowed is None and (start_time is None or (cutoff is not None and turn is None)):
            extra_filtered = True
            continue
        evidence[cid] = entry
    return evidence, extra_filtered


def _snapshot_cache_for(store):
    cache = getattr(store, "__twinwake_snapshot_cache", None)
    if cache is None:
        cache = OrderedDict()
        setattr(store, "__twinwake_snapshot_cache", cache)
    return cache


def _without_daily_auto_rows(chunks, matched, daily_dir):
    """Remove generated descriptions; only the original notes carry their L0 restrictions.

    Inspect whole day pages before applying a section filter: generated rows can
    span chunks, and neither delimiter necessarily belongs to the matched section.
    Preserve handwritten text in mixed chunks without mutating the store.
    """
    pages = {c.path: [] for c in matched if is_daily_index_path(c.path, daily_dir)}
    if not pages:
        return matched
    for chunk in chunks:
        if chunk.path in pages:
            pages[chunk.path].append(chunk)
    cleaned = {}
    for page in pages.values():
        inside = False
        for chunk in sorted(page, key=lambda c: (c.start_line, c.end_line)):
            if not inside and _NOTES_OPEN not in chunk.text:
                continue
            lines = []
            for line in _raw(chunk).splitlines(keepends=True):
                if line.strip() == _NOTES_OPEN:
                    inside = True
                elif line.strip() == _NOTES_CLOSE:
                    inside = False
                elif not inside:
                    lines.append(line)
            text = "".join(lines)
            cleaned[chunk.id] = chunk.model_copy(update={"text": text, "embedding": None}) if text.strip() else None
    return [row for c in matched if (row := cleaned.get(c.id, c)) is not None]


def _physical_neighbor_ids(sources):
    """Index +/-1 within each file before L0, so a revoked row leaves a hole instead of a new edge."""
    paths = {}
    for source in sources:
        paths.setdefault(source["path"], []).append(
            (source["start_line"], source["end_line"], source["source_id"])
        )
    neighbors = {}
    for rows in paths.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda row: row[:2])
        for i, (_, _, key) in enumerate(rows):
            neighbors[key] = tuple(rows[j][2] for j in (i - 1, i + 1) if 0 <= j < len(rows))
    return neighbors


async def _scoped_retrieval(step, query, search_filter, settings, now):
    store = step.file_store
    session_dir = step.config_value("session_dir")
    filter_key = _filter_cache_key(search_filter)
    vis = settings.visibility
    calendar_key = None
    v3_daily_dir = str(step.config_value("daily_dir") or "daily") if is_steno_v3_enabled() else None
    if v3_daily_dir and due_enabled():
        today = (now if vis is not None else now.astimezone()).date()
        calendar_key = (v3_daily_dir, today)
    vis_key = (vis.now.isoformat(), vis.cutoff_turn, vis.paths, vis.profile) if vis is not None else None

    r1_opt = os.getenv("REME_TWINWAKE_R1_OPT", "1") != "0"

    # All bundled backends derive from LocalFileStore. Freeze membership, then
    # release the maintenance guard before invoking the selector.
    async with store._maintenance_guard():  # pylint: disable=protected-access
        store._require_readable_index()  # pylint: disable=protected-access
        store_sig = _fast_store_snapshot_signature(store)
        cache = _snapshot_cache_for(store)
        cache_key = (
            (store_sig, session_dir, filter_key, vis_key, r1_opt, calendar_key, v3_daily_dir)
            if filter_key is not _UNHASHABLE else None
        )
        cached = cache.get(cache_key) if cache_key is not None else None
        # For live (visibility is None) queries, reuse cached snapshot ONLY if:
        # 1) no future-dated chunk was hidden when building the snapshot,
        # 2) now has not moved backwards before built_now, and
        # 3) no cached evidence entry has a timestamp after now.
        if cached is not None and vis is None:
            built_now = cached["built_now"]
            max_ev_time = cached["max_evidence_time"]
            if cached["has_future_chunks"] or now < built_now or (max_ev_time is not None and max_ev_time > now):
                cached = None

        if cached is not None:
            cache.move_to_end(cache_key)
            evidence = cached["evidence"]
            search_store = cached["search_store"]
            native_filter = cached["native_filter"]
            ordered_sources = cached["ordered_sources"]
            ordered_hashes = cached["ordered_hashes"]
            neighbor_ids = cached["neighbor_ids"]
            snapshot_cache_hit = True
            bm25_rebuilt = False
        else:
            matches = store._prepare_search_filter(search_filter)  # pylint: disable=protected-access
            matched_chunks = [chunk for chunk in store.file_chunks.values() if matches(chunk)]
            if v3_daily_dir:
                matched_chunks = _without_daily_auto_rows(store.file_chunks.values(), matched_chunks, v3_daily_dir)
            evidence, hash_by_id = _project_chunks_cached(
                matched_chunks,
                session_dir=session_dir,
                visibility=vis,
                now=now,
            )
            missing_chunks = len(evidence) < len(matched_chunks)
            if calendar_key:
                daily_dir, today = calendar_key
                for cid, ev in list(evidence.items()):
                    journal_day = daily_date(ev.source["path"], daily_dir)
                    if journal_day and journal_day > today:
                        del evidence[cid]
            bm25_rebuilt = False
            if r1_opt:
                all_visible_unfiltered = len(evidence) == len(matched_chunks) and len(matched_chunks) == len(
                    store.file_chunks
                )
                if all_visible_unfiltered or (vis is None and len(evidence) == len(matched_chunks)):
                    if (
                        vis is not None
                        and store.keyword_index is not None
                        and not isinstance(store.keyword_index, BM25Index)
                    ):
                        raise ValueError("Historical TwinWake requires the native BM25 index")
                    search_store, native_filter = store, search_filter
                else:
                    if len(evidence) > 512:
                        search_store = await asyncio.to_thread(_HistoricalPrefix, store, evidence)
                    else:
                        search_store = _HistoricalPrefix(store, evidence)
                    native_filter = {}
                    bm25_rebuilt = True
            else:
                if vis is None and len(evidence) == len(matched_chunks):
                    search_store, native_filter = store, search_filter
                else:
                    search_store, native_filter = _HistoricalPrefix(store, evidence), {}
                    bm25_rebuilt = True
            ordered_sources = chronological(evidence)
            neighbor_ids = (
                _physical_neighbor_ids(entry.source for entry in evidence.values()) if not search_filter else {}
            )
            ordered_hashes = [hash_by_id[src["source_id"]] for src in ordered_sources]
            snapshot_cache_hit = False
            max_ev_time = max(
                (entry.last_time for entry in evidence.values() if entry.last_time is not None),
                default=None,
            )
            if cache_key is not None:
                cache[cache_key] = {
                    "evidence": evidence,
                    "search_store": search_store,
                    "native_filter": native_filter,
                    "ordered_sources": ordered_sources,
                    "ordered_hashes": ordered_hashes,
                    "neighbor_ids": neighbor_ids,
                    "has_future_chunks": missing_chunks,
                    "built_now": now,
                    "max_evidence_time": max_ev_time,
                }
                while len(cache) > _SNAPSHOT_CACHE_LIMIT:
                    cache.popitem(last=False)

        vector = await search_store.vector_search(query, HYBRID_CANDIDATES, native_filter)
        keyword = await search_store.keyword_search(query, HYBRID_CANDIDATES, native_filter)
        fused = await fuse_search_candidates(search_store, query, vector, keyword)

    snapshot_meta = {
        "store_sig": store_sig,
        "ordered_sources": ordered_sources,
        "ordered_hashes": ordered_hashes,
        "neighbor_ids": neighbor_ids,
        "snapshot_cache_hit": snapshot_cache_hit,
        "bm25_rebuilt": bm25_rebuilt,
    }
    return evidence, vector, keyword, fused, snapshot_meta


def _neighbors(selected, evidence):
    return _select_neighbors(selected, evidence, count_tokens, neighbor_seeds=_NEIGHBOR_SEEDS)


def _pack(evidence, selected, card, scored, format_score, *, tz_offset_minutes=None, query=""):
    return pack_l4_context(
        evidence,
        selected,
        card,
        scored,
        format_score,
        count_tokens,
        budget=BUDGET,
        tz_offset_minutes=tz_offset_minutes,
        query=query,
    )


def _enhance_base(query: str, evidence: dict[str, Evidence], base: list[str]) -> tuple[list[str], str]:
    """Isolate the optional reranker from shared projections and the native fallback."""
    try:
        from copy import deepcopy

        from .enhance import enhance_candidates

        # Evidence is frozen, but its cached source and chunk are mutable.
        scoped = deepcopy({key: evidence[key] for key in base})
        result = enhance_candidates(query, scoped, base.copy())
        if type(result) is not tuple or len(result) != 2:
            return base, "invalid_result"
        order, reason = result
        if type(order) is not list or type(reason) is not str or not reason:
            return base, "invalid_result"
        order = order.copy()
        if len(order) != len(base) or any(type(key) is not str for key in order) or set(order) != set(base):
            return base, "invalid_permutation"
        # Never forward arbitrary text from an optional module to response metadata.
        if reason not in {"reordered", "unchanged", "no_signal", "unsupported", "uncertain", "owner", "dependency"}:
            reason = "reordered" if order != base else "unchanged"
        return order, reason
    except Exception:
        return base, "enhance_error"


async def run_search(step, query, search_filter, limit, min_score, tool_context_id):
    """Return None for backends without the native scoped snapshot contract."""
    if not isinstance(step.file_store, LocalFileStore):
        if settings_for(step.app_context).visibility is not None:
            raise ValueError("Historical TwinWake requires a local file store")
        return None
    settings = settings_for(step.app_context)
    if tool_context_id and step.app_context is not None:
        # Serialize use of the existing seen set for overlapping same-context calls.
        locks = step.app_context.metadata.setdefault("__twinwake_context_locks", {})
        lock = locks.setdefault(tool_context_id, asyncio.Lock())
        async with lock:
            return await _run(step, query, search_filter, limit, min_score, tool_context_id, settings)
    return await _run(step, query, search_filter, limit, min_score, tool_context_id, settings)


def _context_get(ctx, key, default=None):
    if ctx is None:
        return default
    getter = getattr(ctx, "get", None)
    if callable(getter):
        try:
            val = getter(key, default)
            return default if val is None else val
        except TypeError:
            val = getter(key)
            return default if val is None else val
    return getattr(ctx, key, default)


def _projected_result(entry, scored):
    row = entry.chunk.model_dump(exclude_none=True, exclude={"embedding"})
    if scored is not None:
        row["scores"] = dict(scored.scores)
    return row


def _revocations(settings, context):
    ids = set()
    for values in (getattr(settings, "revoked_ids", None), _context_get(context, "revoked_ids")):
        if values:
            ids.update((values,) if isinstance(values, str) else values)
    return ids


def _authorized_fallback(step, settings, query, now, evidence, selected):
    """The legacy packer has no L0 or live commit gate. Never give it raw candidates."""
    if getattr(settings, "live_auth_checker", None) or _context_get(step.context, "live_auth_checker"):
        return {}
    vis = settings.visibility
    try:
        records = evidence_map_to_records(
            {key: evidence[key] for key in selected},
            calendar_zone=now.tzinfo if vis else now.astimezone().tzinfo,
        )
        view = build_authorized_view(
            query=query,
            raw_records=records,
            now=now,
            allowed_paths=vis.paths if vis else None,
            cutoff_turn=vis.cutoff_turn if vis else None,
            revoked_ids=_revocations(settings, step.context),
        )
        return {rec.record_id: evidence[rec.record_id] for rec in view.records}
    except Exception:
        return {}


async def _run_steno_v3_branch(
    *,
    step,
    query,
    search_filter,
    limit,
    min_score,
    tool_context_id,
    settings,
    now,
    evidence,
    vector,
    keyword,
    fused,
    scored,
    eligible,
    cap,
    candidate_ids,
    card,
    details,
    hybrid,
    daily_dir,
    seen_ids,
    request_id,
    prepare_ms,
    total_start,
    snapshot_meta,
):
    """Thin Steno v3.2.1 adapter branch (zero LLMSelector calls, R4 GBDT reranker, strict <=4,500 tok cap, fail-closed L4 gate)."""
    budget_cap = min(BUDGET, TOTAL_BUDGET)
    primary_weight, primary_top_k_floor = resolve_steno_v3_fusion_params(
        primary_weight=_context_get(step.context, "steno_v3_primary_weight"),
        primary_top_k_floor=_context_get(step.context, "steno_v3_primary_top_k_floor"),
    )
    fusion_strategy = describe_fusion_strategy(primary_weight, primary_top_k_floor)
    max_primary = max(1, min(limit, _MAX_SELECTED_STENO_V3))
    scoped_filter_active = bool(search_filter or min_score > 0 or tool_context_id)
    neighbor_ids = snapshot_meta.get("neighbor_ids")
    if neighbor_ids is None:
        neighbor_ids = _physical_neighbor_ids(snapshot_meta["ordered_sources"])
    profile = PipelineProfile(
        total_budget=budget_cap,
        max_primary=max_primary,
        neighbor_seed_limit=_NEIGHBOR_SEEDS,
        neighbor_ids={} if scoped_filter_active else neighbor_ids,
        multi_query_primary_weight=primary_weight,
        multi_query_primary_top_k_floor=primary_top_k_floor,
    )
    vis = settings.visibility
    allowed_paths = vis.paths if vis is not None else None
    cutoff_turn = vis.cutoff_turn if vis is not None else None
    revoked_ids = _revocations(settings, step.context)
    live_auth_checker = getattr(settings, "live_auth_checker", None) or _context_get(step.context, "live_auth_checker")
    r4_enabled = is_steno_v3_r4_enabled()
    due_request = None
    if due_enabled():
        cache = getattr(step.file_store, "__steno_due_cache", None)
        if cache is None:
            cache = DueSnapshotCache()
            setattr(step.file_store, "__steno_due_cache", cache)
        due_request = DueRequest(cache, now if vis is not None else now.astimezone(), daily_dir)

    raw_queries = _context_get(step.context, "queries")
    active_queries = (
        [q.strip() for q in raw_queries if isinstance(q, str) and q.strip()]
        if isinstance(raw_queries, (list, tuple))
        else []
    )
    multi_mode = len(active_queries) >= 2
    get_q_emb = getattr(step.file_store, "_get_query_embedding", None)
    supplied_embs = _context_get(step.context, "per_query_embeddings")

    async def _encode_query(q_text: str, idx: int | None = None):
        if (
            idx is not None
            and isinstance(supplied_embs, (list, tuple))
            and idx < len(supplied_embs)
            and supplied_embs[idx] is not None
        ):
            return supplied_embs[idx]
        if callable(get_q_emb):
            try:
                return await get_q_emb(q_text)
            except Exception:
                return None
        return None

    async def _score_r4_for_query(ev_map: dict[str, Evidence], q_text: str, q_emb: object):
        if not r4_enabled:
            return {}, {
                "r4_reranker_active": False,
                "r4_model_version": "disabled",
                "r4_scored_count": 0,
            }
        if not ev_map:
            return {}, {
                "r4_reranker_active": False,
                "r4_model_version": "none",
                "r4_scored_count": 0,
            }
        from .nextgen_v12.multipath_recall import _prepared_tracks

        warm = getattr(step.file_store, "__steno_warmup", None)
        if warm is not None and warm.generation != step.file_store._mutation_generation:
            warm.tracks = None
        token = _prepared_tracks.set(warm.tracks if warm is not None else None)
        try:
            return await asyncio.to_thread(
                score_evidence_with_r4,
                evidence_map=ev_map,
                query=q_text,
                q_vec=q_emb,
                now=now,
                top_k=max_primary,
            )
        except Exception as exc:
            step.logger.warning(
                "Steno v3 R4 reranker fallback request_id=%s error_type=%s err=%s",
                request_id,
                type(exc).__name__,
                exc,
            )
            return {}, {
                "r4_reranker_active": False,
                "r4_model_version": f"error:{type(exc).__name__}",
                "r4_scored_count": 0,
            }
        finally:
            _prepared_tracks.reset(token)

    union_evidence: dict[str, Evidence] = {}
    union_scored: dict[str, object] = dict(scored)
    r4_reranker_active = False
    r4_model_version = "disabled" if not r4_enabled else "none"
    r4_scored_count = 0

    if multi_mode:
        async def _retrieve_one(q_i: str):
            if q_i == query:
                return evidence, vector, fused
            ev_i, vec_i, _kw_i, fused_i, _meta_i = await _scoped_retrieval(
                step, q_i, search_filter, settings, now
            )
            fused_i = demote_daily_index_hits(fused_i, daily_dir)
            if seen_ids:
                ev_i = {k: v for k, v in ev_i.items() if k not in seen_ids}
                vec_i = [c for c in vec_i if c.id not in seen_ids]
                fused_i = [c for c in fused_i if c.id not in seen_ids]
            return ev_i, vec_i, fused_i

        async def _fetch_one(idx: int, q_i: str):
            (ev_i, vec_i, fused_i), emb_i = await asyncio.gather(
                _retrieve_one(q_i),
                _encode_query(q_i, idx),
            )
            if min_score > 0:
                eligible_i = {c.id for c in fused_i if c.id in ev_i and c.score >= min_score}
                r4_ev_i = {cid: ev_i[cid] for cid in eligible_i}
            else:
                r4_ev_i = ev_i
            r4_scores_i, r4_meta_i = await _score_r4_for_query(r4_ev_i, q_i, emb_i)
            return ev_i, vec_i, fused_i, emb_i, r4_scores_i, r4_meta_i

        fetched = await asyncio.gather(
            *(_fetch_one(idx, q_i) for idx, q_i in enumerate(active_queries))
        )

        per_query_raw: list[tuple[list, list, dict[str, float]]] = []
        query_embs: list = []

        # Aggregate strictly in active_queries order so result is 100% deterministic
        # regardless of concurrent task completion order.
        for ev_i, vec_i, fused_i, emb_i, r4_scores_i, r4_meta_i in fetched:
            if r4_meta_i.get("r4_reranker_active"):
                r4_reranker_active = True
            if r4_meta_i.get("r4_model_version") and r4_meta_i["r4_model_version"] != "none":
                r4_model_version = str(r4_meta_i["r4_model_version"])
            r4_scored_count += int(r4_meta_i.get("r4_scored_count") or 0)

            for c in fused_i:
                if c.id in ev_i and (min_score <= 0 or c.score >= min_score):
                    prev = union_scored.get(c.id)
                    if prev is None or c.score > prev.score:
                        union_scored[c.id] = c

            if min_score > 0:
                eligible_i = {c.id for c in fused_i if c.id in ev_i and c.score >= min_score}
                for cid in eligible_i:
                    union_evidence.setdefault(cid, ev_i[cid])
            else:
                for cid, ev_obj in ev_i.items():
                    union_evidence.setdefault(cid, ev_obj)

            per_query_raw.append((vec_i, fused_i, r4_scores_i))
            query_embs.append(emb_i)

        vec_scores_list = [
            ({c.id: float(c.score) for c in vec_i if c.id in union_evidence} or None)
            for vec_i, _, _ in per_query_raw
        ]
        ext_scores_list: list[dict[str, float] | None] = []
        for _, fused_i, r4_scores_i in per_query_raw:
            filtered_r4 = {cid: float(sc) for cid, sc in r4_scores_i.items() if cid in union_evidence}
            if filtered_r4:
                ext_scores_list.append(filtered_r4)
            else:
                native_ext = {
                    c.id: float(c.score)
                    for c in fused_i
                    if c.id in union_evidence and (min_score <= 0 or c.score >= min_score)
                }
                ext_scores_list.append(native_ext or None)
        eff_query_embs = query_embs if any(e is not None for e in query_embs) else None
        trace_embedding_active = bool(eff_query_embs)
        trace_vector_hits = sum(len(v) for v in vec_scores_list if v)

        receipt = await asyncio.to_thread(
            run_reme_multi_with_steno_v3,
            queries=active_queries,
            evidence_map=union_evidence,
            due_request=due_request,
            original_query=query,
            now=now,
            cutoff_turn=cutoff_turn,
            allowed_paths=allowed_paths,
            revoked_ids=revoked_ids,
            scoped_filter_active=scoped_filter_active,
            live_auth_checker=live_auth_checker,
            profile=profile,
            query_embeddings=eff_query_embs,
            precomputed_vec_scores_list=vec_scores_list,
            external_rank_scores_list=ext_scores_list,
            # Fused fallback scores are valid native input, not R4 provenance.
            r4_ids=(key for _, _, r4 in per_query_raw for key in r4),
            request_id=request_id,
        )
    else:
        single_q = active_queries[0] if len(active_queries) == 1 else query
        if single_q != query:
            (ev_s, vec_s, _kw_s, fused_s, _meta_s), q_vec = await asyncio.gather(
                _scoped_retrieval(step, single_q, search_filter, settings, now),
                _encode_query(single_q, 0),
            )
            fused_s = demote_daily_index_hits(fused_s, daily_dir)
            if seen_ids:
                ev_s = {k: v for k, v in ev_s.items() if k not in seen_ids}
                vec_s = [c for c in vec_s if c.id not in seen_ids]
                fused_s = [c for c in fused_s if c.id not in seen_ids]
            scored_s = {c.id: c for c in fused_s if c.id in ev_s and (min_score <= 0 or c.score >= min_score)}
            union_scored.update(scored_s)
            union_evidence = {k: ev_s[k] for k in scored_s} if min_score > 0 else dict(ev_s)
            if not union_evidence:
                q_vec = None
        else:
            vec_s, fused_s = vector, fused
            union_evidence = (
                {key: evidence[key] for key in eligible if key in evidence}
                if min_score > 0
                else dict(evidence)
            )
            q_vec = await _encode_query(single_q, 0) if union_evidence else None
        r4_scores_s, r4_meta_s = await _score_r4_for_query(union_evidence, single_q, q_vec)
        r4_reranker_active = bool(r4_meta_s.get("r4_reranker_active"))
        if r4_meta_s.get("r4_model_version") and r4_meta_s["r4_model_version"] != "none":
            r4_model_version = str(r4_meta_s["r4_model_version"])
        r4_scored_count = int(r4_meta_s.get("r4_scored_count") or 0)

        vec_scores = {c.id: float(c.score) for c in vec_s if c.id in union_evidence} or None
        trace_embedding_active = q_vec is not None
        trace_vector_hits = len(vec_scores) if vec_scores else 0
        filtered_r4_s = {cid: float(sc) for cid, sc in r4_scores_s.items() if cid in union_evidence}
        ext_scores = filtered_r4_s or (
            {
                c.id: float(c.score)
                for c in fused_s
                if c.id in union_evidence and (min_score <= 0 or c.score >= min_score)
            }
            or None
        )
        receipt = await asyncio.to_thread(
            run_reme_with_steno_v3,
            query=single_q,
            evidence_map=union_evidence,
            due_request=due_request,
            now=now,
            cutoff_turn=cutoff_turn,
            allowed_paths=allowed_paths,
            revoked_ids=revoked_ids,
            scoped_filter_active=scoped_filter_active,
            live_auth_checker=live_auth_checker,
            profile=profile,
            query_embedding=q_vec,
            precomputed_vec_scores=vec_scores,
            external_rank_scores=ext_scores,
            r4_ids=filtered_r4_s.keys(),
            request_id=request_id,
        )

    commit_ok = bool(receipt.commit_ok and receipt.final_tokens <= budget_cap)
    reject_reason = receipt.commit_reject_reason
    if receipt.commit_ok and receipt.final_tokens > budget_cap:
        reject_reason = f"hard_budget_exceeded:{receipt.final_tokens}>{budget_cap}"

    if commit_ok:
        primary_ids = list(
            dict.fromkeys(
                it.span.root_id for it in receipt.plan.p1_primary if it.span.root_id in union_evidence
            )
        )
        supp_items = (
            *receipt.plan.p1_anchored,
            *receipt.plan.p2_verbatim,
            *receipt.plan.p2_events,
            *receipt.plan.p2_broad,
            *receipt.plan.p3_neighbors,
            *receipt.plan.p3_recent,
        )
        supplemental_ids = list(
            dict.fromkeys(
                it.span.root_id
                for it in supp_items
                if it.span.root_id in union_evidence and it.span.root_id not in primary_ids
            )
        )
        delivered_ids = primary_ids
        answer_text = receipt.text
    else:
        primary_ids = []
        supplemental_ids = []
        delivered_ids = []
        answer_text = ""

    _emb_store = getattr(step.file_store, "embedding_store", None)
    _as_emb = getattr(_emb_store, "as_embedding", None) if _emb_store is not None else None
    _emb_model_name = getattr(_as_emb, "model_name", None) if _as_emb is not None else None
    _indexed_vec_chunks = sum(
        1 for ev in union_evidence.values() if getattr(ev.chunk, "embedding", None) is not None
    )

    steno_trace = {
        "enabled": True,
        "engine": "steno_v3",
        "query": query,
        "queries": list(active_queries) if active_queries else [query],
        "multi_query": multi_mode,
        "query_count": len(active_queries) if active_queries else 1,
        "requested_limit": int(limit),
        "max_primary": int(profile.max_primary),
        "union_pool_size": len(union_evidence),
        "embedding_active": trace_embedding_active,
        "embedding_model": _emb_model_name,
        "vector_hits": trace_vector_hits,
        "indexed_vector_chunks": _indexed_vec_chunks,
        "r4_reranker_active": r4_reranker_active,
        "r4_model_version": r4_model_version,
        "r4_scored_count": r4_scored_count,
        "due_index_enabled": due_request is not None,
        "due_hits": len(due_request.hits) if due_request else 0,
        "due_delivered": (
            len(due_request.hits.intersection(span.root_id for span in receipt.trace.delivered_spans))
            if due_request and commit_ok else 0
        ),
        "fusion_strategy": fusion_strategy,
        "commit_ok": commit_ok,
        "commit_reject_reason": reject_reason,
        "final_tokens": receipt.final_tokens if commit_ok else 0,
        "budget": budget_cap,
        "l0_admitted": receipt.trace.l0_admitted,
        "l0_rejected": dict(receipt.trace.l0_rejected),
        "l1_channel_counts": dict(receipt.trace.l1_channel_counts),
        "delivered_spans": len(receipt.trace.delivered_spans) if commit_ok else 0,
        "elapsed_ms": round(receipt.trace.elapsed_ms, 2),
    }
    import json as _json
    step.logger.info(f"[steno_v3_trace] {_json.dumps(steno_trace, ensure_ascii=False)}")
    trace = {
        "selection_path": "steno_v3" if commit_ok else "steno_v3_rejected",
        "fallback_reason": None if commit_ok else (reject_reason or "commit_rejected"),
        "model_called": False,
        "timing": {
            "prepare_ms": prepare_ms,
            "bridge_ms": 0.0,
            "model_ms": 0.0,
            "steno_v3_ms": round(receipt.trace.elapsed_ms, 2),
            "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
            "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
            "total_ms": round((monotonic() - total_start) * 1000.0, 2),
        },
        "steno_v3": steno_trace,
    }

    response = step.context.response
    response.answer = answer_text
    if details is not None:
        _, committed = step._dedupe_tool_context(  # pylint: disable=protected-access
            [union_evidence[key].chunk for key in delivered_ids],
            tool_context_id,
            len(delivered_ids),
        )
        response.metadata["dedup"] = {
            **details,
            "skipped_seen": len(scored) - len(eligible),
            "selected_count": len(primary_ids),
            "delivered_count": len(delivered_ids),
            "partial_delivered": [],
            "seen_after": committed["seen_after"],
        }
    if not commit_ok:
        response.metadata["empty_result"] = {
            "reason": "commit_rejected",
            "message": NO_RESULTS_MESSAGE,
        }
    elif not delivered_ids and not answer_text.strip():
        response.metadata["empty_result"] = {
            "reason": "all_returned" if union_scored else "no_results",
            "message": ALL_RETURNED_MESSAGE if union_scored else NO_RESULTS_MESSAGE,
        }

    assembly = {
        "engine": "steno_v3",
        "tokens": receipt.final_tokens if commit_ok else 0,
        "budget": budget_cap,
        "sections": [
            {"source_id": key, "kind": "hit", "status": "packed"} for key in delivered_ids
        ] + [
            {"source_id": key, "kind": "supplemental", "status": "packed"} for key in supplemental_ids
        ],
        "runtime_trace": steno_trace,
    }
    response.metadata.update(
        assembly=assembly,
        runtime_trace=steno_trace,
        link_expansion={},
        counts={
            "vector": len(vector),
            "keyword": len(keyword),
            "selected": len(primary_ids),
            "delivered": len(delivered_ids),
            "partial": 0,
            "supplemental": len(supplemental_ids),
            "returned": len(delivered_ids),
            "hybrid": hybrid,
        },
        # Scores may be from raw index rows; never substitute their text or metadata for the authorized projection.
        results=[_projected_result(union_evidence[key], union_scored.get(key)) for key in primary_ids],
        twinwake={
            "request_id": request_id,
            "candidate_capacity": max(cap, len(union_evidence)),
            "candidate_source_ids": list(dict.fromkeys(
                key for key in (*candidate_ids, *primary_ids)
                if commit_ok and key in union_evidence and key not in receipt.trace.l0_rejected
                and (live_auth_checker is None or key in primary_ids)
            )),
            "appended_source_ids": [],
            "selected_source_ids": primary_ids,
            "card": card,
            "trace": trace,
        },
    )
    return response


async def _run(step, query, search_filter, limit, min_score, tool_context_id, settings):
    total_start = monotonic()
    now = settings.visibility.now if settings.visibility else datetime.now(timezone.utc)
    warm = getattr(step.file_store, "__steno_warmup", None)
    if warm is not None and not warm.task.done():
        await warm.join()
    prepare_start = monotonic()
    evidence, vector, keyword, fused, snapshot_meta = await _scoped_retrieval(step, query, search_filter, settings, now)
    prepare_ms = round((monotonic() - prepare_start) * 1000.0, 2)

    hybrid = bool(vector and keyword)
    daily_dir = str(step.config_value("daily_dir") or "daily")
    # A derived day index is link rows only: keep its score, rank it below notes
    # before candidate truncation, limit slicing, and tool-context deduplication.
    fused = demote_daily_index_hits(fused, daily_dir)
    cap = min(len(dict.fromkeys(chunk.id for chunk in fused if chunk.id in evidence)), _MAX_BASE)
    scored = {c.id: c for c in fused if c.id in evidence and (min_score <= 0 or c.score >= min_score)}
    eligible = list(scored)
    ordered_sources = snapshot_meta["ordered_sources"]
    ordered_hashes = snapshot_meta["ordered_hashes"]
    seen_ids = set()
    if tool_context_id:
        _, details = step._dedupe_tool_context([], tool_context_id, 0)  # pylint: disable=protected-access
        seen = step._tool_context_store(tool_context_id)[step.SEARCH_SEEN_KEY]  # pylint: disable=protected-access
        if seen:
            seen_ids = set(seen)
            eligible = [key for key in eligible if key not in seen]
            evidence = {key: entry for key, entry in evidence.items() if key not in seen}
            cap = min(cap, len(eligible))
            filtered_pairs = [
                (src, h) for src, h in zip(ordered_sources, ordered_hashes) if src["source_id"] not in seen
            ]
            ordered_sources = [p[0] for p in filtered_pairs]
            ordered_hashes = [p[1] for p in filtered_pairs]
    else:
        details = None
    max_selected = min(limit, _MAX_SELECTED, cap)
    selected = eligible[:max_selected]
    card = _clear_card()
    appended = []
    candidate_ids = eligible[:cap]
    request_id = uuid4().hex
    trace = {
        "selection_path": "fallback",
        "fallback_reason": "empty_candidates",
        "model_called": False,
        "timing": {
            "prepare_ms": prepare_ms,
            "bridge_ms": 0.0,
            "model_ms": 0.0,
            "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
            "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
        },
    }
    enhance = os.getenv("REME_TWINWAKE_ENHANCE") == "1"
    if enhance:
        enhancement = {"applied": False, "reason": "empty_candidates", "count": 0}

    v12_applied = False
    v12_trace = None
    steno_v3_fallback = False
    if is_steno_v3_enabled():
        try:
            return await _run_steno_v3_branch(
                step=step,
                query=query,
                search_filter=search_filter,
                limit=limit,
                min_score=min_score,
                tool_context_id=tool_context_id,
                settings=settings,
                now=now,
                evidence=evidence,
                vector=vector,
                keyword=keyword,
                fused=fused,
                scored=scored,
                eligible=eligible,
                cap=cap,
                candidate_ids=candidate_ids,
                card=card,
                details=details,
                hybrid=hybrid,
                daily_dir=daily_dir,
                seen_ids=seen_ids,
                request_id=request_id,
                prepare_ms=prepare_ms,
                total_start=total_start,
                snapshot_meta=snapshot_meta,
            )
        except Exception as exc:
            steno_v3_fallback = True
            evidence = _authorized_fallback(step, settings, query, now, evidence, selected)
            selected = candidate_ids = list(evidence)
            scored = {key: scored[key] for key in selected}
            eligible = selected
            step.logger.warning(
                "Steno v3 fallback request_id=%s error_type=%s",
                request_id,
                type(exc).__name__,
            )
            trace = {
                "selection_path": "fallback",
                "fallback_reason": f"steno_v3_error:{type(exc).__name__}",
                "model_called": False,
                "timing": {
                    "prepare_ms": prepare_ms,
                    "bridge_ms": 0.0,
                    "model_ms": 0.0,
                    "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
                    "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
                },
                "steno_v3": {
                    "enabled": True,
                    "fallback": True,
                    "fallback_reason": f"steno_v3_error:{type(exc).__name__}",
                },
            }

    if not steno_v3_fallback and is_v12_retrieval_enabled():
        v12_evidence = (
            {key: evidence[key] for key in eligible if key in evidence}
            if min_score > 0
            else evidence
        )
        q_vec = None
        if v12_evidence:
            get_q_emb = getattr(step.file_store, "_get_query_embedding", None)
            if callable(get_q_emb):
                try:
                    q_vec = await get_q_emb(query)
                except Exception:
                    q_vec = None
        v12_top_k = min(limit, _MAX_SELECTED, len(v12_evidence))
        v12_selected, v12_trace = await asyncio.to_thread(
            run_v12_retrieval_bridge,
            query=query,
            evidence=v12_evidence,
            native_selected=selected,
            now=now,
            top_k=v12_top_k,
            q_vec=q_vec,
            daily_dir=daily_dir,
        )
        if min_score > 0:
            v12_selected = [cid for cid in v12_selected if cid in v12_evidence]
        if not v12_trace["v12_fallback"] and v12_selected:
            selected = v12_selected
            candidate_ids = list(v12_selected)
            v12_applied = True
            trace = {
                "selection_path": "v12_retrieval",
                "fallback_reason": None,
                "model_called": False,
                "timing": {
                    "prepare_ms": prepare_ms,
                    "bridge_ms": 0.0,
                    "model_ms": 0.0,
                    "v12_ms": v12_trace["latency_ms"],
                    "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
                    "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
                },
                "v12_retrieval": v12_trace,
            }

    if candidate_ids and not v12_applied and not steno_v3_fallback:
        # Reserve slots inside the observed union so R18 has room to admit
        # clue matches while preserving the native leading result window.
        reserve = min(_MAX_APPEND, cap - max_selected) if min_score <= 0 else 0
        base = candidate_ids[: cap - reserve]
        if enhance:
            order, reason = _enhance_base(query, evidence, base)
            enhancement = {"applied": order != base, "reason": reason, "count": len(base)}
            base = order
        bridge_timeout = _env_timeout("REME_TWINWAKE_BRIDGE_TIMEOUT", 30.0)
        model_timeout = _env_timeout("REME_TWINWAKE_MODEL_TIMEOUT", 20.0)
        bridge_timing = {}
        try:
            from .twinwake_core import BridgeProcessError, BridgeTimeoutError, retrieve

            request = {
                "schema_version": 1,
                "request_id": request_id,
                "question": query,
                "now": now.isoformat(),
                "cutoff_turn": settings.visibility.cutoff_turn if settings.visibility else None,
                "sources": ordered_sources,
                "base_candidate_ids": base,
                "limits": {
                    "max_append": reserve,
                    "max_candidates": cap,
                    "max_selected": max_selected,
                    "max_model_tokens": _MODEL_TOKENS,
                },
                "profile": settings.visibility.profile if settings.visibility else "short",
            }
            # Bridge preparation/finalization timeout is decoupled from selector model_timeout.
            result = await retrieve(
                request,
                select=build_selector(step, settings, request_id, model_timeout=model_timeout),
                source_hashes=ordered_hashes,
                bridge_timeout=bridge_timeout,
                timing_out=bridge_timing,
            )
            proposed, additions, from_model = (
                result[key] for key in ("candidate_source_ids", "appended_source_ids", "selected_source_ids")
            )
            if not (
                len(proposed) == len(set(proposed)) <= cap
                and proposed == base + additions
                and len(additions) <= reserve
                and set(proposed) <= evidence.keys()
                and len(from_model) == len(set(from_model)) <= max_selected
                and set(from_model) <= set(proposed)
            ):
                raise ValueError("TwinWake returned evidence outside the request limits")
            candidate_ids, appended, trace = proposed, additions, dict(result["trace"])
            trace["timing"] = {
                "prepare_ms": prepare_ms,
                "sync_ms": bridge_timing.get("sync_ms", 0.0),
                "upserted_count": bridge_timing.get("upserted_count", 0),
                "bridge_prepare_ms": bridge_timing.get("bridge_prepare_ms", 0.0),
                "bridge_finalize_ms": bridge_timing.get("bridge_finalize_ms", 0.0),
                "bridge_ms": round(bridge_timing.get("sync_ms", 0.0) + bridge_timing.get("bridge_ms", 0.0), 2),
                "model_ms": bridge_timing.get("model_ms", 0.0),
                "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
                "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
                "corpus_cache_hit": bridge_timing.get("corpus_cache_hit", False),
                "index_cache_hit": bridge_timing.get("index_cache_hit", False),
                "index_mode": bridge_timing.get("index_mode", "none"),
            }
            if trace["selection_path"] == "model" and from_model:
                selected = sorted(
                    from_model,
                    key=lambda key: is_daily_index_path(evidence[key].chunk.path, daily_dir),
                )
                card = result["card"]
            elif trace["selection_path"] == "fallback":
                step.logger.warning(
                    "TwinWake fallback request_id=%s reason=%s prepare_ms=%.1f bridge_ms=%.1f model_ms=%.1f",
                    request_id,
                    trace.get("fallback_reason"),
                    prepare_ms,
                    trace["timing"]["bridge_ms"],
                    trace["timing"]["model_ms"],
                )
        except Exception as exc:
            error_type = type(exc).__name__
            stderr_tail = getattr(exc, "stderr_tail", "") or ""
            if isinstance(exc, BridgeTimeoutError):
                fallback_reason = "bridge_timeout"
            elif isinstance(exc, BridgeProcessError):
                fallback_reason = "bridge_process_error"
            elif isinstance(exc, SelectorTimeoutError):
                fallback_reason = exc.reason
            elif isinstance(exc, SelectorCancelledError):
                fallback_reason = exc.reason
            elif isinstance(exc, ValueError):
                fallback_reason = "invalid_core_result"
            else:
                fallback_reason = "core_error"
            bridge_ms = round(bridge_timing.get("sync_ms", 0.0) + bridge_timing.get("bridge_ms", 0.0), 2)
            model_ms = bridge_timing.get("model_ms", 0.0)
            # Keep logs free of request payloads or credentials while preserving diagnostic signals.
            stderr_preview = stderr_tail[-400:] if stderr_tail else ""
            step.logger.warning(
                "TwinWake selection fallback request_id=%s reason=%s error_type=%s "
                "prepare_ms=%.1f bridge_ms=%.1f model_ms=%.1f stderr_tail=%r",
                request_id,
                fallback_reason,
                error_type,
                prepare_ms,
                bridge_ms,
                model_ms,
                stderr_preview,
            )
            trace = {
                "selection_path": "fallback",
                "fallback_reason": fallback_reason,
                "error_type": error_type,
                "model_called": None,
                "timing": {
                    "prepare_ms": prepare_ms,
                    "bridge_ms": bridge_ms,
                    "model_ms": model_ms,
                    "snapshot_cache_hit": snapshot_meta["snapshot_cache_hit"],
                    "bm25_rebuilt": snapshot_meta["bm25_rebuilt"],
                },
            }
            if stderr_preview:
                trace["stderr_tail"] = stderr_preview

    if v12_trace is not None and "v12_retrieval" not in trace:
        trace["v12_retrieval"] = v12_trace
    if enhance:
        trace["enhancement"] = enhancement
    trace.setdefault("timing", {})["total_ms"] = round((monotonic() - total_start) * 1000.0, 2)

    response = step.context.response
    tz_offset_minutes = int(now.utcoffset().total_seconds() // 60) if now.utcoffset() is not None else 480
    response.answer, assembly, card = _pack(
        evidence,
        selected,
        card,
        scored,
        lambda scores: step._format_scores(scores, hybrid),  # pylint: disable=protected-access
        tz_offset_minutes=tz_offset_minutes,
        query=query,
    )
    sections = assembly.get("sections") or []
    packed_primary_set = {
        s["source_id"]
        for s in sections
        if s.get("kind") in ("hit", "fallback") and s.get("status") == "packed" and s.get("source_id") in evidence
    }
    partial_ids = [
        s["source_id"]
        for s in sections
        if s.get("status") == "partial" and s.get("source_id") in evidence
    ]
    supplemental_ids = [
        s["source_id"]
        for s in sections
        if s.get("kind") in ("neighbor", "recent") and s.get("status") == "packed" and s.get("source_id") in evidence
    ]
    delivered_ids = [key for key in selected if key in packed_primary_set]
    if details is not None:
        _, committed = step._dedupe_tool_context(  # pylint: disable=protected-access
            [evidence[key].chunk for key in delivered_ids],
            tool_context_id,
            len(delivered_ids),
        )
        response.metadata["dedup"] = {
            **details,
            "skipped_seen": len(scored) - len(eligible),
            "selected_count": len(selected),
            "delivered_count": len(delivered_ids),
            "partial_delivered": partial_ids,
            "seen_after": committed["seen_after"],
        }
    if not selected:
        response.metadata["empty_result"] = {
            "reason": "all_returned" if scored else "no_results",
            "message": ALL_RETURNED_MESSAGE if scored else NO_RESULTS_MESSAGE,
        }
    response.metadata.update(
        assembly=assembly,
        runtime_trace=assembly.get("runtime_trace"),
        link_expansion={},
        counts={
            "vector": len(vector),
            "keyword": len(keyword),
            "selected": len(selected),
            "delivered": len(delivered_ids),
            "partial": len(partial_ids),
            "supplemental": len(supplemental_ids),
            "returned": len(delivered_ids),
            "hybrid": hybrid,
        },
        results=[
            _projected_result(evidence[key], scored.get(key))
            if steno_v3_fallback
            else scored.get(key, evidence[key].chunk).model_dump(exclude_none=True, exclude={"embedding"})
            for key in selected
        ],
        twinwake={
            "request_id": request_id,
            "candidate_capacity": cap,
            "candidate_source_ids": candidate_ids,
            "appended_source_ids": appended,
            "selected_source_ids": selected,
            "card": card,
            "trace": trace,
        },
    )
    return response
