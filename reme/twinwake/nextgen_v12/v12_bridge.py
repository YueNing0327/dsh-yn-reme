"""ReMe TwinWake <-> NextGen V12 Retrieval Bridge.

Bridges ReMe's full visible `Evidence` snapshot (post-`_scoped_retrieval`, pre-`_pack`)
to `ReMeTwinWakeV12Adapter` with:
  - Bidirectional `int tid <-> str chunk.id` mapping.
  - Explicit `authorized=True` (ReMe visibility/allowlist already enforced upstream).
  - Strict UTC timestamp normalization for dated transcripts and undated `.md` notes
    (anchored to `now - 1s` when undated, clamped `<= now_utc`).
  - Safe dense embedding alignment (passes dense vectors iff query + all chunks share
    a finite real embedding dimension; otherwise runs lexical/graph/temporal/session-broad).
  - Zero-crash outer fail-safe fallback preserving native ReMe candidate ordering and
    returning structured `v12_trace` telemetry for `response.metadata["twinwake"]["trace"]`.
"""

from __future__ import annotations

import array
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import blake2b
import math
import os
import re
import threading
import time
from typing import Any

from ...steps.index._ranking import is_daily_index_path
from .multipath_recall import MultiPathRecallIndex, _HAS_NUMPY, np
from .reme_adapter import (
    ENV_TOGGLE_NAME,
    ReMeTwinWakeV12Adapter,
    is_v12_retrieval_enabled,
)
from .retrieval_engine import MODEL_VERSION

_PATH_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DEFAULT_ADAPTER: ReMeTwinWakeV12Adapter | None = None
_ADAPTER_LOCK = threading.Lock()
_SNAPSHOT_CACHE_MAXSIZE = 8
_SNAPSHOT_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True)
class _CachedV12Snapshot:
    mp_index: MultiPathRecallIndex
    tid_to_cid: dict[int, str]
    cid_to_tid: dict[str, int]
    has_dense_vecs: bool
    built_now_utc: datetime
    built_now_str: str
    has_clamped_time: bool


@dataclass
class _InFlightV12Build:
    event: threading.Event
    snapshot: _CachedV12Snapshot | None = None
    error: BaseException | None = None


_V12_SNAPSHOT_CACHE: OrderedDict[tuple[Any, ...], _CachedV12Snapshot] = OrderedDict()
_V12_SNAPSHOT_INFLIGHT: dict[tuple[Any, ...], _InFlightV12Build] = {}
_V12_SNAPSHOT_CACHE_EPOCH: int = 0
_V12_SNAPSHOT_CACHE_STATS: dict[str, int] = {"hits": 0, "misses": 0, "evictions": 0, "coalesced": 0}
_VEC_DIGEST_CACHE_MAXSIZE = 32768
_VEC_DIGEST_CACHE_LOCK = threading.Lock()
# Maps id(readonly_ndarray) -> (ndarray_ref, 16-byte blake2b digest).
# Holding ndarray_ref inside the bounded LRU guarantees id() cannot be reused while cached,
# and only writeable==False ndarrays are eligible so in-place mutation is physically impossible.
_READONLY_VEC_DIGEST_CACHE: OrderedDict[int, tuple[Any, bytes]] = OrderedDict()


def get_v12_adapter() -> ReMeTwinWakeV12Adapter:
    """Return the process-wide cached `ReMeTwinWakeV12Adapter` instance."""
    global _DEFAULT_ADAPTER
    with _ADAPTER_LOCK:
        if _DEFAULT_ADAPTER is None:
            _DEFAULT_ADAPTER = ReMeTwinWakeV12Adapter()
        return _DEFAULT_ADAPTER


def clear_v12_snapshot_cache() -> None:
    """Clear the process-wide V12 index snapshot LRU cache."""
    global _V12_SNAPSHOT_CACHE_EPOCH
    with _SNAPSHOT_CACHE_LOCK:
        _V12_SNAPSHOT_CACHE_EPOCH += 1
        _V12_SNAPSHOT_CACHE.clear()
        _V12_SNAPSHOT_CACHE_STATS["hits"] = 0
        _V12_SNAPSHOT_CACHE_STATS["misses"] = 0
        _V12_SNAPSHOT_CACHE_STATS["evictions"] = 0
        _V12_SNAPSHOT_CACHE_STATS["coalesced"] = 0


def get_v12_snapshot_cache_stats() -> dict[str, int]:
    """Return current V12 index snapshot LRU cache size and hit/miss/eviction counters."""
    with _SNAPSHOT_CACHE_LOCK:
        return {
            "size": len(_V12_SNAPSHOT_CACHE),
            "maxsize": _SNAPSHOT_CACHE_MAXSIZE,
            "hits": _V12_SNAPSHOT_CACHE_STATS["hits"],
            "misses": _V12_SNAPSHOT_CACHE_STATS["misses"],
            "evictions": _V12_SNAPSHOT_CACHE_STATS["evictions"],
            "coalesced": _V12_SNAPSHOT_CACHE_STATS["coalesced"],
        }


def reset_v12_adapter() -> None:
    """Reset the process-wide cached adapter and snapshot cache (useful for tests or weight reload)."""
    global _DEFAULT_ADAPTER
    with _ADAPTER_LOCK:
        if _DEFAULT_ADAPTER is not None:
            _DEFAULT_ADAPTER.reset_engine()
        _DEFAULT_ADAPTER = None
    clear_v12_snapshot_cache()


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_utc_iso(dt: datetime) -> str:
    return _to_utc(dt).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _extract_path_date_utc(path: str, now_utc: datetime) -> datetime | None:
    match = _PATH_DATE_RE.search(path)
    if not match:
        return None
    try:
        parsed_day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    candidate = datetime(parsed_day.year, parsed_day.month, parsed_day.day, tzinfo=timezone.utc)
    if candidate <= now_utc:
        return candidate
    return None


def _coerce_finite_vec(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    if _HAS_NUMPY and isinstance(raw, np.ndarray):
        if raw.ndim != 1 or raw.shape[0] == 0 or raw.dtype.kind not in ("i", "u", "f"):
            return None
        arr = np.asarray(raw, dtype=np.float64)
        if not bool(np.all(np.isfinite(arr))):
            return None
        return arr.tolist()
    tolist = getattr(raw, "tolist", None)
    if callable(tolist):
        raw = tolist()
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    out: list[float] = []
    for item in raw:
        if isinstance(item, bool):
            return None
        try:
            val = float(item)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(val):
            return None
        out.append(val)
    return out


def _coerce_finite_vec_fast(raw: Any, expected_dim: int) -> Any:
    """Fast-path 1D vector validation returning a 1D np.ndarray (when NumPy is available) or list[float]."""
    if raw is None:
        return None
    if _HAS_NUMPY and isinstance(raw, np.ndarray):
        if raw.ndim != 1 or raw.shape[0] != expected_dim or raw.dtype.kind not in ("i", "u", "f"):
            return None
        if not bool(np.all(np.isfinite(raw))):
            return None
        return raw
    vec = _coerce_finite_vec(raw)
    if vec is None or len(vec) != expected_dim:
        return None
    return vec


def _hash_embedding(hasher: Any, raw: Any) -> None:
    if raw is None:
        hasher.update(b"\x00N")
        return
    if _HAS_NUMPY and isinstance(raw, np.ndarray):
        if not raw.flags.writeable:
            key = id(raw)
            with _VEC_DIGEST_CACHE_LOCK:
                cached = _READONLY_VEC_DIGEST_CACHE.get(key)
                if cached is not None and cached[0] is raw:
                    _READONLY_VEC_DIGEST_CACHE.move_to_end(key)
                    hasher.update(cached[1])
                    return
            eh = blake2b(digest_size=16)
            eh.update(b"\x00A")
            eh.update(raw.dtype.str.encode("ascii"))
            eh.update(f":{raw.shape}:".encode("ascii"))
            arr = raw if raw.flags.c_contiguous else np.ascontiguousarray(raw)
            eh.update(memoryview(arr))
            dig = b"\x00H" + eh.digest()
            with _VEC_DIGEST_CACHE_LOCK:
                _READONLY_VEC_DIGEST_CACHE[key] = (raw, dig)
                _READONLY_VEC_DIGEST_CACHE.move_to_end(key)
                while len(_READONLY_VEC_DIGEST_CACHE) > _VEC_DIGEST_CACHE_MAXSIZE:
                    _READONLY_VEC_DIGEST_CACHE.popitem(last=False)
            hasher.update(dig)
            return
        hasher.update(b"\x00A")
        hasher.update(raw.dtype.str.encode("ascii"))
        hasher.update(f":{raw.shape}:".encode("ascii"))
        arr = raw if raw.flags.c_contiguous else np.ascontiguousarray(raw)
        hasher.update(memoryview(arr))
        return
    if isinstance(raw, (list, tuple)):
        hasher.update(b"\x00L")
        hasher.update(f"{len(raw)}:".encode("ascii"))
        try:
            buf = array.array("d", raw)
            hasher.update(memoryview(buf))
            return
        except (TypeError, ValueError, OverflowError):
            pass
    hasher.update(b"\x00R")
    hasher.update(repr(raw).encode("utf-8", errors="replace"))


def _compute_evidence_snapshot_key(
    evidence: Mapping[str, Any],
    *,
    now_utc: datetime,
    q_dim: int | None,
) -> tuple[str, int | None, str]:
    """Build a strict content+scope+vector+date fingerprint for visible `evidence`."""
    h = blake2b(digest_size=24)
    h.update(f"{len(evidence)}|{q_dim}|".encode("ascii"))
    include_vecs = q_dim is not None
    for cid, entry in evidence.items():
        h.update(b"\x1e")
        h.update(str(cid).encode("utf-8", errors="replace"))
        source = getattr(entry, "source", None)
        path = str(source.get("path", "")) if isinstance(source, Mapping) else ""
        h.update(b"\x1f")
        h.update(path.encode("utf-8", errors="replace"))
        first_time = getattr(entry, "first_time", None)
        last_time = getattr(entry, "last_time", None)
        h.update(b"\x1f")
        if isinstance(first_time, datetime):
            h.update(_format_utc_iso(first_time).encode("ascii"))
        h.update(b"\x1f")
        if isinstance(last_time, datetime):
            h.update(_format_utc_iso(last_time).encode("ascii"))
        utterances = source.get("utterances") if isinstance(source, Mapping) else None
        if isinstance(utterances, Sequence):
            for utt in utterances:
                if not isinstance(utt, Mapping):
                    continue
                h.update(b"\x1d")
                h.update(str(utt.get("speaker") or "").encode("ascii", errors="replace"))
                h.update(b":")
                h.update(str(utt.get("text") or "").encode("utf-8", errors="replace"))
        else:
            h.update(b"\x1c")
            h.update(str(getattr(entry, "body", "") or "").encode("utf-8", errors="replace"))
        if include_vecs:
            chunk = getattr(entry, "chunk", None)
            _hash_embedding(h, getattr(chunk, "embedding", None))
    return (h.hexdigest(), q_dim, now_utc.date().isoformat())


def _extract_turn_texts(entry: Any) -> tuple[str, str]:
    user_parts: list[str] = []
    asst_parts: list[str] = []
    source = getattr(entry, "source", None)
    utterances = source.get("utterances") if isinstance(source, Mapping) else None
    if isinstance(utterances, Sequence):
        for utt in utterances:
            if not isinstance(utt, Mapping):
                continue
            text = str(utt.get("text") or "").strip()
            if not text:
                continue
            speaker = utt.get("speaker")
            if speaker in ("assistant", "system"):
                asst_parts.append(text)
            else:
                user_parts.append(text)
    if not user_parts and not asst_parts:
        body = str(getattr(entry, "body", "") or "").strip()
        if body:
            user_parts.append(body)
    return "\n".join(user_parts), "\n".join(asst_parts)


def project_evidence_to_v12_turns(
    evidence: Mapping[str, Any],
    *,
    now: datetime,
    q_vec: Any = None,
) -> tuple[list[dict[str, Any]], list[list[float]] | None, list[float] | None, dict[int, str], dict[str, int], str]:
    """Project ReMe visible `Evidence` mapping into strict V12 `turns` + optional dense vectors.

    Returns `(turns, turn_vecs, clean_q_vec, tid_to_cid, cid_to_tid, now_str)`.
    Undated `.md` notes are anchored deterministically to a path date (if `<= now`) or `now - 1s`
    so they are never dropped or rejected by V12's strict UTC eligibility contract.
    """
    now_utc = _to_utc(now)
    now_str = _format_utc_iso(now_utc)
    anchor_utc = now_utc - timedelta(seconds=1)

    turns: list[dict[str, Any]] = []
    tid_to_cid: dict[int, str] = {}
    cid_to_tid: dict[str, int] = {}

    clean_q_vec = _coerce_finite_vec(q_vec)
    q_dim = len(clean_q_vec) if clean_q_vec is not None else None
    candidate_vecs: list[list[float]] | None = [] if q_dim is not None else None

    for tid, (cid, entry) in enumerate(evidence.items(), start=1):
        tid_to_cid[tid] = cid
        cid_to_tid[cid] = tid

        source = getattr(entry, "source", None)
        path = str(source.get("path", "")) if isinstance(source, Mapping) else ""
        first_time = getattr(entry, "first_time", None)
        last_time = getattr(entry, "last_time", None)

        if isinstance(first_time, datetime):
            spoken_dt = min(_to_utc(first_time), now_utc)
        elif isinstance(last_time, datetime):
            spoken_dt = min(_to_utc(last_time), now_utc)
        else:
            spoken_dt = _extract_path_date_utc(path, now_utc) or anchor_utc

        if isinstance(last_time, datetime):
            known_dt = max(min(_to_utc(last_time), now_utc), spoken_dt)
        else:
            known_dt = spoken_dt

        spoken_str = _format_utc_iso(spoken_dt)
        known_str = _format_utc_iso(known_dt)
        user_text, asst_text = _extract_turn_texts(entry)

        turns.append(
            {
                "id": tid,
                "user": user_text,
                "assistant": asst_text,
                "spoken_at": spoken_str,
                "known_at": known_str,
                "time": spoken_str,
                "date": spoken_str[:10],
                "session_id": path or f"chunk_{tid}",
                "authorized": True,
            },
        )

        if candidate_vecs is not None and q_dim is not None:
            chunk = getattr(entry, "chunk", None)
            emb = _coerce_finite_vec(getattr(chunk, "embedding", None))
            if emb is not None and len(emb) == q_dim:
                candidate_vecs.append(emb)
            else:
                candidate_vecs = None

    if candidate_vecs is None or len(candidate_vecs) != len(turns):
        turn_vecs: list[list[float]] | None = None
        eff_q_vec: list[float] | None = None
    else:
        turn_vecs = candidate_vecs
        eff_q_vec = clean_q_vec

    return turns, turn_vecs, eff_q_vec, tid_to_cid, cid_to_tid, now_str


def _project_evidence_for_snapshot(
    evidence: Mapping[str, Any],
    *,
    now_utc: datetime,
    clean_q_vec: list[float] | None,
) -> tuple[list[dict[str, Any]], Any, list[float] | None, dict[int, str], dict[str, int], str, bool]:
    now_str = _format_utc_iso(now_utc)
    anchor_utc = now_utc - timedelta(seconds=1)

    turns: list[dict[str, Any]] = []
    tid_to_cid: dict[int, str] = {}
    cid_to_tid: dict[str, int] = {}

    q_dim = len(clean_q_vec) if clean_q_vec is not None else None
    candidate_vecs: list[Any] | None = [] if q_dim is not None else None
    has_clamped_time = False

    for tid, (cid, entry) in enumerate(evidence.items(), start=1):
        tid_to_cid[tid] = cid
        cid_to_tid[cid] = tid

        source = getattr(entry, "source", None)
        path = str(source.get("path", "")) if isinstance(source, Mapping) else ""
        first_time = getattr(entry, "first_time", None)
        last_time = getattr(entry, "last_time", None)

        if isinstance(first_time, datetime):
            ft_utc = _to_utc(first_time)
            if ft_utc > now_utc:
                has_clamped_time = True
            spoken_dt = min(ft_utc, now_utc)
        elif isinstance(last_time, datetime):
            lt_utc = _to_utc(last_time)
            if lt_utc > now_utc:
                has_clamped_time = True
            spoken_dt = min(lt_utc, now_utc)
        else:
            spoken_dt = _extract_path_date_utc(path, now_utc) or anchor_utc

        if isinstance(last_time, datetime):
            lt_utc = _to_utc(last_time)
            if lt_utc > now_utc:
                has_clamped_time = True
            known_dt = max(min(lt_utc, now_utc), spoken_dt)
        else:
            known_dt = spoken_dt

        spoken_str = _format_utc_iso(spoken_dt)
        known_str = _format_utc_iso(known_dt)
        user_text, asst_text = _extract_turn_texts(entry)

        turns.append(
            {
                "id": tid,
                "user": user_text,
                "assistant": asst_text,
                "spoken_at": spoken_str,
                "known_at": known_str,
                "time": spoken_str,
                "date": spoken_str[:10],
                "session_id": path or f"chunk_{tid}",
                "authorized": True,
            },
        )

        if candidate_vecs is not None and q_dim is not None:
            chunk = getattr(entry, "chunk", None)
            emb = _coerce_finite_vec_fast(getattr(chunk, "embedding", None), q_dim)
            if emb is not None:
                candidate_vecs.append(emb)
            else:
                candidate_vecs = None

    if candidate_vecs is None or len(candidate_vecs) != len(turns):
        turn_vecs: Any = None
        eff_q_vec: list[float] | None = None
    elif _HAS_NUMPY:
        turn_vecs = np.asarray(candidate_vecs, dtype=np.float64)
        eff_q_vec = clean_q_vec
    else:
        turn_vecs = candidate_vecs
        eff_q_vec = clean_q_vec

    return turns, turn_vecs, eff_q_vec, tid_to_cid, cid_to_tid, now_str, has_clamped_time


def _snapshot_time_ok(cached: _CachedV12Snapshot, now_utc: datetime, now_str: str) -> bool:
    return now_str == cached.built_now_str if cached.has_clamped_time else now_utc >= cached.built_now_utc


def _build_v12_snapshot_uncached(
    evidence: Mapping[str, Any],
    *,
    now_utc: datetime,
    clean_q_vec: list[float] | None,
) -> tuple[_CachedV12Snapshot, list[float] | None]:
    turns, turn_vecs, eff_q_vec, tid_to_cid, cid_to_tid, built_now_str, has_clamped_time = (
        _project_evidence_for_snapshot(
            evidence,
            now_utc=now_utc,
            clean_q_vec=clean_q_vec,
        )
    )
    mp_index = MultiPathRecallIndex.from_visible_subset(
        turns,
        turn_vecs,
        list(range(len(turns))),
        now_str=built_now_str,
    )
    snapshot = _CachedV12Snapshot(
        mp_index=mp_index,
        tid_to_cid=tid_to_cid,
        cid_to_tid=cid_to_tid,
        has_dense_vecs=turn_vecs is not None,
        built_now_utc=now_utc,
        built_now_str=built_now_str,
        has_clamped_time=has_clamped_time,
    )
    return snapshot, eff_q_vec


def _get_or_build_v12_snapshot(
    evidence: Mapping[str, Any],
    *,
    now: datetime,
    q_vec: Any,
) -> tuple[_CachedV12Snapshot, list[float] | None, str, bool]:
    now_utc = _to_utc(now)
    now_str = _format_utc_iso(now_utc)
    clean_q_vec = _coerce_finite_vec(q_vec)
    q_dim = len(clean_q_vec) if clean_q_vec is not None else None
    cache_key = _compute_evidence_snapshot_key(evidence, now_utc=now_utc, q_dim=q_dim)

    # Singleflight per cache_key: different snapshots never block each other,
    # concurrent identical-snapshot misses share one build, and failures/cancellations
    # always clean up and wake waiters so callers can safely retry without deadlocks.
    waited_once = False
    while True:
        inflight: _InFlightV12Build | None = None
        is_builder = False
        build_epoch = 0
        with _SNAPSHOT_CACHE_LOCK:
            cached = _V12_SNAPSHOT_CACHE.get(cache_key)
            if cached is not None and _snapshot_time_ok(cached, now_utc, now_str):
                _V12_SNAPSHOT_CACHE.move_to_end(cache_key)
                _V12_SNAPSHOT_CACHE_STATS["hits"] += 1
                eff_q_vec = clean_q_vec if cached.has_dense_vecs else None
                return cached, eff_q_vec, now_str, True

            existing_inflight = _V12_SNAPSHOT_INFLIGHT.get(cache_key)
            if existing_inflight is not None and not waited_once:
                inflight = existing_inflight
            else:
                build_epoch = _V12_SNAPSHOT_CACHE_EPOCH
                if existing_inflight is None:
                    inflight = _InFlightV12Build(event=threading.Event())
                    _V12_SNAPSHOT_INFLIGHT[cache_key] = inflight
                is_builder = True

        if not is_builder and inflight is not None:
            waited_once = True
            inflight.event.wait()
            snap = inflight.snapshot
            if snap is not None and _snapshot_time_ok(snap, now_utc, now_str):
                with _SNAPSHOT_CACHE_LOCK:
                    if _V12_SNAPSHOT_CACHE.get(cache_key) is snap:
                        _V12_SNAPSHOT_CACHE.move_to_end(cache_key)
                    _V12_SNAPSHOT_CACHE_STATS["hits"] += 1
                    _V12_SNAPSHOT_CACHE_STATS["coalesced"] += 1
                eff_q_vec = clean_q_vec if snap.has_dense_vecs else None
                return snap, eff_q_vec, now_str, True
            # Builder failed, was cancelled, or produced a timestamp-incompatible snapshot:
            # fall through and attempt a clean build on the next iteration.
            continue

        try:
            snapshot, eff_q_vec = _build_v12_snapshot_uncached(
                evidence,
                now_utc=now_utc,
                clean_q_vec=clean_q_vec,
            )
        except BaseException as exc:
            if inflight is not None:
                inflight.error = exc
            raise
        else:
            with _SNAPSHOT_CACHE_LOCK:
                _V12_SNAPSHOT_CACHE_STATS["misses"] += 1
                if _V12_SNAPSHOT_CACHE_EPOCH == build_epoch:
                    _V12_SNAPSHOT_CACHE[cache_key] = snapshot
                    _V12_SNAPSHOT_CACHE.move_to_end(cache_key)
                    while len(_V12_SNAPSHOT_CACHE) > _SNAPSHOT_CACHE_MAXSIZE:
                        _V12_SNAPSHOT_CACHE.popitem(last=False)
                        _V12_SNAPSHOT_CACHE_STATS["evictions"] += 1
            if inflight is not None:
                inflight.snapshot = snapshot
            return snapshot, eff_q_vec, now_str, False
        finally:
            if inflight is not None:
                with _SNAPSHOT_CACHE_LOCK:
                    if _V12_SNAPSHOT_INFLIGHT.get(cache_key) is inflight:
                        _V12_SNAPSHOT_INFLIGHT.pop(cache_key, None)
                inflight.event.set()


def _make_trace(
    *,
    v12_enabled: bool,
    v12_fallback: bool,
    fallback_reason: str | None,
    order_changed: bool,
    pool_size: int,
    latency_ms: float,
    backend: str,
    model_version: str = MODEL_VERSION,
    snapshot_cache_hit: bool = False,
) -> dict[str, Any]:
    return {
        "v12_enabled": v12_enabled,
        "v12_fallback": v12_fallback,
        "fallback_reason": fallback_reason,
        "order_changed": order_changed,
        "pool_size": int(pool_size),
        "latency_ms": round(float(latency_ms), 4),
        "backend": str(backend),
        "model_version": str(model_version),
        "snapshot_cache_hit": bool(snapshot_cache_hit),
    }


def _resolve_adagres_alpha(env: Mapping[str, str] | None = None) -> float:
    src = os.environ if env is None else env
    raw = src.get("REME_TWINWAKE_V12_ADAGRES_ALPHA")
    if raw is None or not str(raw).strip():
        return 0.20
    try:
        val = float(str(raw).strip())
        return val if math.isfinite(val) and val >= 0.0 else 0.0
    except ValueError:
        return 0.20


def _apply_adagres_dedup(
    candidates: Sequence[Mapping[str, Any]] | None,
    scores: Sequence[float] | None,
    turn_vecs: Any,
    *,
    top_k: int,
    alpha: float,
) -> list[int] | None:
    """Apply closed-form AdaGReS semantic redundancy penalty over V12 candidates (pure CPU, O(KN))."""
    if alpha <= 0.0 or top_k <= 1 or candidates is None or scores is None:
        return None
    if len(candidates) <= 1 or len(candidates) != len(scores):
        return None
    if turn_vecs is None or not _HAS_NUMPY or np is None:
        return None
    try:
        mat = np.asarray(turn_vecs, dtype=np.float32)
        if mat.ndim != 2 or mat.shape[0] == 0 or mat.shape[1] == 0:
            return None
        n = len(candidates)
        if n <= 1:
            return None
        score_arr = np.asarray([float(x) for x in scores], dtype=np.float64)
        order = np.argsort(-score_arr, kind="stable")
        tids = [int(candidates[int(i)]["tid"]) for i in order]
        score_arr = score_arr[order]
        idxs = [tid - 1 for tid in tids]
        if any(idx < 0 or idx >= mat.shape[0] for idx in idxs):
            return None
        vecs = mat[idxs]
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        vecs = vecs / norms
        sim_mat = np.clip(vecs @ vecs.T, -1.0, 1.0)

        s_hi = float(score_arr[0])
        s_lo = float(score_arr[min(n - 1, 29)])
        norm_scores = np.clip((score_arr - s_lo) / max(1e-6, s_hi - s_lo), 0.0, 1.0)

        n_top = min(n, 30)
        if n_top < 3:
            return tids[:top_k]
        tri = sim_mat[:n_top, :n_top][np.triu_indices(n_top, k=1)]
        sim_std = float(np.std(tri))
        beta_star = (
            min(1.0, max(0.0, float(np.std(norm_scores[:n_top])) / max(0.05, sim_std)))
            if sim_std > 1e-6
            else 0.0
        )
        beta = alpha * beta_star
        if beta <= 1e-9:
            return tids[:top_k]

        limit = min(int(top_k), n)
        used = np.zeros(n, dtype=bool)
        max_sim = np.zeros(n, dtype=np.float32)
        chosen: list[int] = []
        for step in range(limit):
            if step == 0:
                best = 0
            else:
                vals = norm_scores + 1e-4 * score_arr - beta * max_sim
                vals = np.where(used, -1e18, vals)
                best = int(np.argmax(vals))
            chosen.append(tids[best])
            used[best] = True
            np.maximum(max_sim, sim_mat[:, best], out=max_sim)
        return chosen
    except Exception:
        return None


def run_v12_retrieval_bridge(
    *,
    query: str,
    evidence: Mapping[str, Any],
    native_selected: Sequence[str],
    now: datetime,
    top_k: int,
    q_vec: Any = None,
    adapter: ReMeTwinWakeV12Adapter | None = None,
    env: Mapping[str, str] | None = None,
    daily_dir: str = "daily",
) -> tuple[list[str], dict[str, Any]]:
    """Run NextGen V12 retrieval over full visible `evidence` with zero-crash fallback.

    Returns `(selected_chunk_ids, v12_trace)`.
    When `REME_TWINWAKE_V12_RETRIEVAL != '1'` or on any bridge/runtime/weight error,
    preserves `native_selected` untouched and reports honest fallback telemetry.
    """
    t0 = time.perf_counter()
    native_list = list(native_selected)
    v12_enabled = is_v12_retrieval_enabled(env)
    if not v12_enabled:
        return native_list, _make_trace(
            v12_enabled=False,
            v12_fallback=True,
            fallback_reason="disabled_by_env",
            order_changed=False,
            pool_size=len(evidence),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            backend="native_rrf_fallback",
        )

    if not evidence or top_k <= 0:
        return native_list, _make_trace(
            v12_enabled=True,
            v12_fallback=True,
            fallback_reason="empty_candidates",
            order_changed=False,
            pool_size=len(evidence),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            backend="native_rrf_fallback",
        )

    try:
        eff_adapter = adapter if adapter is not None else get_v12_adapter()
        daily_index_count = sum(
            1 for entry in evidence.values() if is_daily_index_path(entry.chunk.path, daily_dir)
        )
        snapshot_cache_hit = False
        if isinstance(eff_adapter, ReMeTwinWakeV12Adapter):
            snapshot, eff_q_vec, now_str, snapshot_cache_hit = _get_or_build_v12_snapshot(
                evidence,
                now=now,
                q_vec=q_vec,
            )
            tid_to_cid = snapshot.tid_to_cid
            cid_to_tid = snapshot.cid_to_tid
            native_tids = [cid_to_tid[cid] for cid in native_list if cid in cid_to_tid]
            retrieve_top_k = min(len(tid_to_cid), int(top_k) + daily_index_count)
            res = eff_adapter.retrieve(
                None,
                None,
                query,
                eff_q_vec,
                now_str,
                mp_index=snapshot.mp_index,
                top_k=retrieve_top_k,
                enabled=True,
                fallback_fn=lambda: native_tids,
                compute_baseline_diff=False,
            )
        else:
            turns, turn_vecs, eff_q_vec, tid_to_cid, cid_to_tid, now_str = project_evidence_to_v12_turns(
                evidence,
                now=now,
                q_vec=q_vec,
            )
            native_tids = [cid_to_tid[cid] for cid in native_list if cid in cid_to_tid]
            retrieve_top_k = min(len(turns), int(top_k) + daily_index_count)
            res = eff_adapter.retrieve(
                turns,
                turn_vecs,
                query,
                eff_q_vec,
                now_str,
                top_k=retrieve_top_k,
                enabled=True,
                fallback_fn=lambda: native_tids,
            )
        rt = res.get("runtime_trace") or {}
        if rt.get("v12_fallback", True):
            return native_list, _make_trace(
                v12_enabled=True,
                v12_fallback=True,
                fallback_reason=str(rt.get("fallback_reason") or "adapter_fallback"),
                order_changed=False,
                pool_size=int(rt.get("pool_size", len(evidence))),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                backend=str(rt.get("backend") or "native_rrf_fallback"),
                model_version=str(rt.get("model_version") or MODEL_VERSION),
                snapshot_cache_hit=snapshot_cache_hit,
            )

        raw_top_tids = res.get("top_k_tids") or ()
        adagres_alpha = _resolve_adagres_alpha(env)
        if isinstance(eff_adapter, ReMeTwinWakeV12Adapter) and adagres_alpha > 0.0:
            deduped_tids = _apply_adagres_dedup(
                res.get("candidates"),
                res.get("scores"),
                getattr(snapshot.mp_index, "_raw_turn_vecs", None),
                top_k=retrieve_top_k,
                alpha=adagres_alpha,
            )
            if deduped_tids:
                raw_top_tids = deduped_tids

        mapped: list[str] = []
        seen_cids: set[str] = set()
        for raw_tid in raw_top_tids:
            cid = tid_to_cid.get(int(raw_tid))
            if cid is not None and cid in evidence and cid not in seen_cids:
                seen_cids.add(cid)
                mapped.append(cid)

        if not mapped:
            return native_list, _make_trace(
                v12_enabled=True,
                v12_fallback=True,
                fallback_reason="empty_v12_output",
                order_changed=False,
                pool_size=int(rt.get("pool_size", len(evidence))),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                backend="native_rrf_fallback",
                model_version=str(rt.get("model_version") or MODEL_VERSION),
                snapshot_cache_hit=snapshot_cache_hit,
            )

        mapped = sorted(
            mapped,
            key=lambda key: is_daily_index_path(evidence[key].chunk.path, daily_dir),
        )[: int(top_k)]

        return mapped, _make_trace(
            v12_enabled=True,
            v12_fallback=False,
            fallback_reason=None,
            order_changed=mapped != native_list,
            pool_size=int(rt.get("pool_size", len(evidence))),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            backend=str(rt.get("backend") or "pure_python"),
            model_version=str(rt.get("model_version") or MODEL_VERSION),
            snapshot_cache_hit=snapshot_cache_hit,
        )
    except Exception as exc:
        return native_list, _make_trace(
            v12_enabled=True,
            v12_fallback=True,
            fallback_reason=f"bridge_error:{type(exc).__name__}: {exc}",
            order_changed=False,
            pool_size=len(evidence),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            backend="native_rrf_fallback",
        )


__all__ = [
    "ENV_TOGGLE_NAME",
    "clear_v12_snapshot_cache",
    "get_v12_adapter",
    "get_v12_snapshot_cache_stats",
    "is_v12_retrieval_enabled",
    "project_evidence_to_v12_turns",
    "reset_v12_adapter",
    "run_v12_retrieval_bridge",
]
