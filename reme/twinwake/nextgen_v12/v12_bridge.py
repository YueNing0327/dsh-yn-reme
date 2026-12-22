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

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
import math
import re
import time
from typing import Any

from ...steps.index._ranking import is_daily_index_path
from .reme_adapter import (
    ENV_TOGGLE_NAME,
    ReMeTwinWakeV12Adapter,
    is_v12_retrieval_enabled,
)
from .retrieval_engine import MODEL_VERSION

_PATH_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DEFAULT_ADAPTER: ReMeTwinWakeV12Adapter | None = None


def get_v12_adapter() -> ReMeTwinWakeV12Adapter:
    """Return the process-wide cached `ReMeTwinWakeV12Adapter` instance."""
    global _DEFAULT_ADAPTER
    if _DEFAULT_ADAPTER is None:
        _DEFAULT_ADAPTER = ReMeTwinWakeV12Adapter()
    return _DEFAULT_ADAPTER


def reset_v12_adapter() -> None:
    """Reset the process-wide cached adapter (useful for tests or weight reload)."""
    global _DEFAULT_ADAPTER
    if _DEFAULT_ADAPTER is not None:
        _DEFAULT_ADAPTER.reset_engine()
    _DEFAULT_ADAPTER = None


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
    }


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
        turns, turn_vecs, eff_q_vec, tid_to_cid, cid_to_tid, now_str = project_evidence_to_v12_turns(
            evidence,
            now=now,
            q_vec=q_vec,
        )
        eff_adapter = adapter if adapter is not None else get_v12_adapter()
        native_tids = [cid_to_tid[cid] for cid in native_list if cid in cid_to_tid]
        daily_index_count = sum(
            1 for entry in evidence.values() if is_daily_index_path(entry.chunk.path, daily_dir)
        )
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
            )

        mapped: list[str] = []
        seen_cids: set[str] = set()
        for raw_tid in res.get("top_k_tids") or ():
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
    "get_v12_adapter",
    "is_v12_retrieval_enabled",
    "project_evidence_to_v12_turns",
    "reset_v12_adapter",
    "run_v12_retrieval_bridge",
]
