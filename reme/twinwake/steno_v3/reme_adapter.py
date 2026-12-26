"""Thin, non-invasive adapter bridging existing ReMe `Evidence` & Five4 turns into Steno v3.

Zero monkey-patching, zero `sys.modules` hot-swapping, zero reverse dependency from `steno_v3` core.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone, tzinfo
import math
import os
import re
from collections.abc import Mapping
from typing import Any, Iterable, Sequence

from .contracts import LiveAuthChecker, PipelineProfile, RenderReceipt
from .l0_auth import parse_iso_timestamp
from .pipeline import StenoV3Pipeline
from .due_runtime import DueRequest

ENV_STENO_V3: str = "REME_STENO_V3"
ENV_STENO_V3_R4: str = "REME_STENO_V3_R4"
ENV_STENO_V3_PRIMARY_WEIGHT: str = "REME_STENO_V3_PRIMARY_WEIGHT"
ENV_STENO_V3_PRIMARY_TOP_K_FLOOR: str = "REME_STENO_V3_PRIMARY_TOP_K_FLOOR"
_FALSEY_ENV_VALUES: frozenset[str] = frozenset({"0", "false", "off", "no"})


def is_steno_v3_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True by default when REME_STENO_V3 is unset; '0'/'false'/'off'/'no' rolls back to legacy."""
    src = os.environ if env is None else env
    raw = src.get(ENV_STENO_V3)
    if raw is None:
        return True
    val = str(raw).strip().lower()
    if not val:
        return True
    return val not in _FALSEY_ENV_VALUES


def is_steno_v3_r4_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True by default when REME_STENO_V3_R4 is unset; '0'/'false'/'off'/'no' disables R4 reranker."""
    src = os.environ if env is None else env
    raw = src.get(ENV_STENO_V3_R4)
    if raw is None:
        return True
    val = str(raw).strip().lower()
    if not val:
        return True
    return val not in _FALSEY_ENV_VALUES


def resolve_steno_v3_fusion_params(
    env: Mapping[str, str] | None = None,
    *,
    primary_weight: float | None = None,
    primary_top_k_floor: int | None = None,
) -> tuple[float, int]:
    """Resolve 7-Arm multi-query fusion parameters from explicit args or env vars (default 1.0 / 0)."""
    src = os.environ if env is None else env

    eff_weight = 1.0
    if primary_weight is not None and not isinstance(primary_weight, bool):
        try:
            w = float(primary_weight)
            if math.isfinite(w) and w > 0.0:
                eff_weight = w
        except (TypeError, ValueError):
            pass
    else:
        raw_w = src.get(ENV_STENO_V3_PRIMARY_WEIGHT)
        if raw_w is not None and str(raw_w).strip():
            try:
                w = float(str(raw_w).strip())
                if math.isfinite(w) and w > 0.0:
                    eff_weight = w
            except ValueError:
                pass

    eff_floor = 0
    if primary_top_k_floor is not None and not isinstance(primary_top_k_floor, bool):
        try:
            eff_floor = max(0, int(primary_top_k_floor))
        except (TypeError, ValueError):
            pass
    else:
        raw_f = src.get(ENV_STENO_V3_PRIMARY_TOP_K_FLOOR)
        if raw_f is not None and str(raw_f).strip():
            try:
                eff_floor = max(0, int(str(raw_f).strip()))
            except ValueError:
                pass

    return eff_weight, eff_floor


def describe_fusion_strategy(primary_weight: float, primary_top_k_floor: int) -> dict[str, Any]:
    """Return structured fusion_strategy observability payload for runtime_trace / steno_trace."""
    if primary_top_k_floor > 0:
        mode = "asymmetric_anchored"
    elif abs(primary_weight - 1.0) > 1e-9:
        mode = "weighted_rrf"
    else:
        mode = "equal_rrf"
    return {
        "mode": mode,
        "primary_weight": float(primary_weight),
        "primary_top_k_floor": int(primary_top_k_floor),
    }


def score_evidence_with_r4(
    *,
    evidence_map: Mapping[str, Any],
    query: str,
    q_vec: Any = None,
    now: datetime | None = None,
    top_k: int = 12,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Score visible `Evidence` map with bundled R4 GBDT reranker if enabled.

    Returns `(scores_by_chunk_id, r4_meta)` where `r4_meta` has keys:
    `r4_reranker_active`, `r4_model_version`, `r4_scored_count`.
    """
    if not is_steno_v3_r4_enabled(env):
        return {}, {
            "r4_reranker_active": False,
            "r4_model_version": "disabled",
            "r4_scored_count": 0,
        }
    from .debiased_reranker import get_default_r4_scorer

    if not evidence_map or not isinstance(query, str) or not query.strip():
        scorer = get_default_r4_scorer()
        return {}, {
            "r4_reranker_active": False,
            "r4_model_version": scorer.model_version,
            "r4_scored_count": 0,
        }
    scorer = get_default_r4_scorer()
    scores = scorer.score_evidence_map(
        evidence_map=evidence_map,
        query=query,
        q_vec=q_vec,
        now=now,
        top_k=top_k,
        correction_protect=True,
    )
    return scores, {
        "r4_reranker_active": bool(scores),
        "r4_model_version": scorer.model_version,
        "r4_scored_count": len(scores),
    }


try:
    import numpy as _np  # type: ignore
except Exception:  # pragma: no cover
    _np = None


def _coerce_embedding(raw: Any) -> Any:
    if raw is None:
        return None
    if _np is not None and isinstance(raw, _np.ndarray):
        if raw.ndim != 1 or raw.shape[0] == 0 or raw.dtype.kind not in ("i", "u", "f"):
            return None
        if not bool(_np.all(_np.isfinite(raw))):
            return None
        if raw.dtype == _np.float32 and not raw.flags.writeable:
            return raw
        arr = _np.array(raw, dtype=_np.float32, copy=True)
        arr.setflags(write=False)
        return arr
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
    return tuple(out)


def _coerce_str_tuple(*values: Any) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for val in values:
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, str):
            s = val.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
        elif isinstance(val, (list, tuple, set)):
            for item in val:
                if item is None or isinstance(item, bool):
                    continue
                s = str(item).strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
    return tuple(out)


def _first_present(primary: Mapping[str, Any], secondary: Mapping[str, Any], *keys: str) -> Any:
    for mapping in (primary, secondary):
        for key in keys:
            val = mapping.get(key)
            if val is not None and val != "":
                return val
    return None


_FIVE4_FIELDS = {
    "five4_op": ("op",),
    "five4_item": ("item",),
    "five4_target": ("target",),
    "event_type": (),
    "date_clue_text": (),
    "status": (),
}
_FIVE4_KEYS = frozenset(_FIVE4_FIELDS).union(*_FIVE4_FIELDS.values())
_PATH_DAY = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


def _path_stamp(path: str, zone: tzinfo) -> str | None:
    """Same calendar pattern as v12; retain future dates so L0 can reject them."""
    match = _PATH_DAY.search(path)
    if match:
        try:
            return datetime.combine(date.fromisoformat(match[0]), time.min, tzinfo=zone).isoformat()
        except ValueError:
            pass
    return None


def _calendar_zone(now: datetime | str | None, request: DueRequest | None) -> tzinfo:
    clock = request.now if request else parse_iso_timestamp(now)
    return clock.tzinfo if clock and clock.tzinfo else timezone.utc


def evidence_map_to_records(
    evidence_map: Mapping[str, Any],
    *,
    five4_turns: Sequence[Mapping[str, Any]] = (),
    neighbor_ids: Iterable[str] = (),
    recent_ids: Iterable[str] = (),
    calendar_zone: tzinfo = timezone.utc,
) -> list[dict[str, Any]]:
    """Convert ReMe projection `Evidence` objects and optional Five4 turns into L0 raw_records."""
    nbr_set = set(neighbor_ids)
    rec_set = set(recent_ids)
    records: list[dict[str, Any]] = []

    for eid, ev in evidence_map.items():
        source = getattr(ev, "source", None)
        if not isinstance(source, dict) and not isinstance(source, Mapping):
            source = {}
        chunk = getattr(ev, "chunk", None)
        utts = source.get("utterances") or ()
        # Most projected chunks contain one unsigned note. Avoid four passes and
        # three temporary joins, without assigning the body to a conversation role.
        if isinstance(utts, (list, tuple)) and len(utts) == 1 and isinstance(utts[0], dict):
            speaker = utts[0].get("speaker")
            unsigned = speaker is None
            raw_text = (utts[0].get("text") or "").strip()
            user = raw_text if speaker == "user" else ""
            assistant = raw_text if speaker == "assistant" else ""
        else:
            unsigned = True
            raw_parts, user_parts, asst_parts = [], [], []
            for u in utts:
                if not isinstance(u, Mapping):
                    unsigned = False
                    continue
                speaker = u.get("speaker")
                unsigned = unsigned and speaker is None
                if text := u.get("text"):
                    raw_parts.append(text)
                    if speaker == "user":
                        user_parts.append(text)
                    elif speaker == "assistant":
                        asst_parts.append(text)
            raw_text = "\n".join(raw_parts).strip()
            user = "\n".join(user_parts).strip()
            assistant = "\n".join(asst_parts).strip()

        meta = getattr(chunk, "metadata", None) if chunk is not None else {}
        if not isinstance(meta, dict) and not isinstance(meta, Mapping):
            meta = {}

        path = str(source.get("path") or getattr(chunk, "path", ""))
        first_time = getattr(ev, "first_time", None)
        last_time = getattr(ev, "last_time", None)
        ts = source.get("time")
        if ts is None and isinstance(first_time, datetime):
            ts = first_time.isoformat()
        elif ts is None and isinstance(last_time, datetime):
            ts = last_time.isoformat()
        known_at = _first_present(meta, source, "known_at")
        if isinstance(known_at, date):
            known_at = known_at.isoformat()
        if isinstance(last_time, datetime):
            # An earlier declaration cannot override a later physical observation.
            declared = parse_iso_timestamp(known_at)
            if known_at is None or (declared and declared < parse_iso_timestamp(last_time)):
                known_at = last_time.isoformat()

        path_date = False
        if ts is None:
            ts = _first_present(meta, source, "timestamp", "known_at")
            if isinstance(ts, date):
                ts = ts.isoformat()
            if ts is None and path.lower().endswith(".md"):
                ts = _path_stamp(path, calendar_zone)
                path_date = ts is not None

        if not raw_text:
            raw_text = str(getattr(ev, "body", "") or "").strip()

        supersedes_ids = _coerce_str_tuple(
            meta.get("supersedes_ids"),
            meta.get("supersedes"),
            source.get("supersedes_ids"),
            source.get("supersedes"),
        )
        entity_keys = _coerce_str_tuple(
            meta.get("entity_keys"),
            meta.get("entities"),
            source.get("entity_keys"),
            source.get("entities"),
        )

        extra: dict[str, Any] = {
            "is_neighbor": str(eid) in nbr_set,
            "is_recent": str(eid) in rec_set,
        }
        if path_date:
            extra["_path_date"] = True
        # Unsigned notes are usable as evidence but are not attributed user quotes.
        if unsigned and path.lower().endswith(".md"):
            extra["_note_body"] = True
        if source.get("time") is None and first_time != last_time:
            # Unknown lines cannot inherit a neighbouring utterance's timestamp.
            extra["_uncertain_timestamp"] = True
        rec: dict[str, Any] = {
            "id": str(source.get("source_id") or eid),
            "path": path,
            "start_line": int(source.get("start_line") or (getattr(chunk, "start_line", 0) if chunk is not None else 0)),
            "end_line": int(source.get("end_line") or (getattr(chunk, "end_line", 0) if chunk is not None else 0)),
            "session": source.get("session") or meta.get("session"),
            "session_id": source.get("session_id") or meta.get("session_id"),
            "turn": source.get("turn"),
            "timestamp": ts,
            "known_at": known_at,
            "user": user,
            "assistant": assistant,
            "text": raw_text,
            "entity_keys": entity_keys,
            "supersedes_ids": supersedes_ids,
            "extra": extra,
        }
        for flag in ("revoked", "_REVOKED", "secret", "_SECRET"):
            if meta.get(flag) is True or source.get(flag) is True:
                rec[flag] = True
        if not _FIVE4_KEYS.isdisjoint(meta) or not _FIVE4_KEYS.isdisjoint(source):
            for key, aliases in _FIVE4_FIELDS.items():
                value = _first_present(meta, source, key, *aliases)
                if value is not None:
                    rec[key] = extra[key] = value
        emb = _coerce_embedding(getattr(chunk, "embedding", None)) if chunk is not None else None
        if emb is not None:
            rec["embedding"] = emb
        records.append(rec)

    for idx, row in enumerate(five4_turns):
        rid = str(row.get("id") or f"five4_{idx}")
        extra = {}
        if row.get("source"):
            extra["source_locator"] = str(row["source"])
        if row.get("event_type") is not None:
            extra["event_type"] = row["event_type"]
        if row.get("status") is not None:
            extra["status"] = row["status"]
        rec = {
            "id": rid,
            "path": str(row.get("path") or ""),
            "start_line": int(row.get("line") or row.get("start_line") or 0),
            "end_line": int(row.get("end_line") or row.get("line") or 0),
            "session": row.get("session"),
            "session_id": row.get("session_id"),
            "turn": row.get("turn") if isinstance(row.get("turn"), int) else None,
            "timestamp": row.get("time") or row.get("timestamp"),
            "known_at": row.get("known_at"),
            "user": str(row.get("user") or "").strip(),
            "assistant": str(row.get("assistant") or "").strip(),
            "text": str(row.get("text") or row.get("user") or "").strip(),
            "entity_keys": _coerce_str_tuple(row.get("entity_keys")),
            "supersedes_ids": _coerce_str_tuple(row.get("supersedes_ids"), row.get("supersedes")),
            "five4_op": row.get("op") or row.get("five4_op"),
            "five4_item": row.get("item") or row.get("five4_item"),
            "five4_target": row.get("target") or row.get("five4_target"),
            "date_clue_text": row.get("date_clue_text") or "",
            "extra": extra,
        }
        if row.get("event_type") is not None:
            rec["event_type"] = row["event_type"]
        if row.get("status") is not None:
            rec["status"] = row["status"]
        if row.get("source_version"):
            rec["source_version"] = str(row["source_version"])
        records.append(rec)

    return records


def run_reme_with_steno_v3(
    *,
    query: str,
    evidence_map: Mapping[str, Any],
    five4_turns: Sequence[Mapping[str, Any]] = (),
    neighbor_ids: Iterable[str] = (),
    recent_ids: Iterable[str] = (),
    now: datetime | str | None = None,
    cutoff_turn: int | None = None,
    domain: str = "default",
    auth_version: str = "v1",
    allowed_paths: Iterable[str] | None = None,
    revoked_ids: Iterable[str] | None = None,
    scoped_filter_active: bool = False,
    live_auth_checker: LiveAuthChecker | None = None,
    profile: PipelineProfile | None = None,
    query_embedding: Sequence[float] | None = None,
    precomputed_vec_scores: Mapping[str, float] | None = None,
    external_rank_scores: Mapping[str, float] | None = None,
    r4_ids: Iterable[str] | None = None,
    request_id: str | None = None,
    due_request: DueRequest | None = None,
) -> RenderReceipt:
    """One-call drop-in entry point to run Steno v3 over ReMe + Five4 payloads."""
    raw = evidence_map_to_records(
        evidence_map,
        five4_turns=five4_turns,
        neighbor_ids=neighbor_ids,
        recent_ids=recent_ids,
        calendar_zone=_calendar_zone(now, due_request),
    )
    return StenoV3Pipeline(profile=profile, due_request=due_request).run(
        query=query,
        raw_records=raw,
        now=now,
        cutoff_turn=cutoff_turn,
        domain=domain,
        auth_version=auth_version,
        allowed_paths=allowed_paths,
        revoked_ids=revoked_ids,
        scoped_filter_active=scoped_filter_active,
        live_auth_checker=live_auth_checker,
        query_embedding=query_embedding,
        precomputed_vec_scores=precomputed_vec_scores,
        external_rank_scores=external_rank_scores,
        r4_ids=r4_ids,
        request_id=request_id,
    )


def run_reme_multi_with_steno_v3(
    *,
    queries: Sequence[str],
    evidence_map: Mapping[str, Any],
    original_query: str | None = None,
    five4_turns: Sequence[Mapping[str, Any]] = (),
    neighbor_ids: Iterable[str] = (),
    recent_ids: Iterable[str] = (),
    now: datetime | str | None = None,
    cutoff_turn: int | None = None,
    domain: str = "default",
    auth_version: str = "v1",
    allowed_paths: Iterable[str] | None = None,
    revoked_ids: Iterable[str] | None = None,
    scoped_filter_active: bool = False,
    live_auth_checker: LiveAuthChecker | None = None,
    profile: PipelineProfile | None = None,
    query_embeddings: Sequence[Sequence[float] | None] | None = None,
    precomputed_vec_scores_list: Sequence[Mapping[str, float] | None] | None = None,
    external_rank_scores_list: Sequence[Mapping[str, float] | None] | None = None,
    r4_ids: Iterable[str] | None = None,
    request_id: str | None = None,
    due_request: DueRequest | None = None,
) -> RenderReceipt:
    """One-call multi-query drop-in entry point to run Steno v3 over ReMe + Five4 payloads."""
    raw = evidence_map_to_records(
        evidence_map,
        five4_turns=five4_turns,
        neighbor_ids=neighbor_ids,
        recent_ids=recent_ids,
        calendar_zone=_calendar_zone(now, due_request),
    )
    eff_profile = profile
    if eff_profile is None:
        pw, pf = resolve_steno_v3_fusion_params()
        if pw != 1.0 or pf != 0:
            eff_profile = PipelineProfile(
                multi_query_primary_weight=pw,
                multi_query_primary_top_k_floor=pf,
            )
    return StenoV3Pipeline(profile=eff_profile, due_request=due_request).run_multi_query(
        queries=queries,
        raw_records=raw,
        original_query=original_query,
        now=now,
        cutoff_turn=cutoff_turn,
        domain=domain,
        auth_version=auth_version,
        allowed_paths=allowed_paths,
        revoked_ids=revoked_ids,
        scoped_filter_active=scoped_filter_active,
        live_auth_checker=live_auth_checker,
        query_embeddings=query_embeddings,
        precomputed_vec_scores_list=precomputed_vec_scores_list,
        external_rank_scores_list=external_rank_scores_list,
        r4_ids=r4_ids,
        request_id=request_id,
    )
