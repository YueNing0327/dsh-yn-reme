"""Thin, non-invasive adapter bridging existing ReMe `Evidence` & Five4 turns into Steno v3.

Zero monkey-patching, zero `sys.modules` hot-swapping, zero reverse dependency from `steno_v3` core.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from .contracts import LiveAuthChecker, PipelineProfile, RenderReceipt
from .pipeline import StenoV3Pipeline


def evidence_map_to_records(
    evidence_map: Mapping[str, Any],
    *,
    five4_turns: Sequence[Mapping[str, Any]] = (),
    neighbor_ids: Iterable[str] = (),
    recent_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Convert ReMe projection `Evidence` objects and optional Five4 turns into L0 raw_records."""
    nbr_set = set(neighbor_ids)
    rec_set = set(recent_ids)
    records: list[dict[str, Any]] = []

    for eid, ev in evidence_map.items():
        source = getattr(ev, "source", None) or {}
        chunk = getattr(ev, "chunk", None)
        utts = source.get("utterances") or ()
        user_parts = [u.get("text", "") for u in utts if isinstance(u, Mapping) and u.get("speaker") == "user"]
        asst_parts = [u.get("text", "") for u in utts if isinstance(u, Mapping) and u.get("speaker") == "assistant"]
        raw_parts = [u.get("text", "") for u in utts if isinstance(u, Mapping) and u.get("text")]

        meta = getattr(chunk, "metadata", None) if chunk is not None else {}
        if not isinstance(meta, Mapping):
            meta = {}

        records.append(
            {
                "id": str(source.get("source_id") or eid),
                "path": str(source.get("path") or (getattr(chunk, "path", "") if chunk is not None else "")),
                "start_line": int(source.get("start_line") or (getattr(chunk, "start_line", 0) if chunk is not None else 0)),
                "end_line": int(source.get("end_line") or (getattr(chunk, "end_line", 0) if chunk is not None else 0)),
                "session": source.get("session") or meta.get("session"),
                "session_id": source.get("session_id") or meta.get("session_id"),
                "turn": source.get("turn"),
                "timestamp": source.get("time"),
                "user": "\n".join(p for p in user_parts if p).strip(),
                "assistant": "\n".join(p for p in asst_parts if p).strip(),
                "text": "\n".join(p for p in raw_parts if p).strip(),
                "entity_keys": tuple(meta.get("entity_keys") or ()),
                "supersedes_ids": tuple(meta.get("supersedes_ids") or ()),
                "extra": {
                    "is_neighbor": str(eid) in nbr_set,
                    "is_recent": str(eid) in rec_set,
                },
            }
        )

    for idx, row in enumerate(five4_turns):
        rid = str(row.get("id") or f"five4_{idx}")
        records.append(
            {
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
                "entity_keys": tuple(row.get("entity_keys") or ()),
                "supersedes_ids": tuple(row.get("supersedes_ids") or ()),
                "five4_op": row.get("op") or row.get("five4_op"),
                "five4_item": row.get("item") or row.get("five4_item"),
                "five4_target": row.get("target") or row.get("five4_target"),
                "date_clue_text": row.get("date_clue_text") or "",
            }
        )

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
    allowed_paths: Iterable[str] | None = None,
    revoked_ids: Iterable[str] | None = None,
    scoped_filter_active: bool = False,
    live_auth_checker: LiveAuthChecker | None = None,
    profile: PipelineProfile | None = None,
    precomputed_vec_scores: Mapping[str, float] | None = None,
    external_rank_scores: Mapping[str, float] | None = None,
) -> RenderReceipt:
    """One-call drop-in entry point to run Steno v3 over ReMe + Five4 payloads."""
    raw = evidence_map_to_records(
        evidence_map,
        five4_turns=five4_turns,
        neighbor_ids=neighbor_ids,
        recent_ids=recent_ids,
    )
    return StenoV3Pipeline(profile=profile).run(
        query=query,
        raw_records=raw,
        now=now,
        cutoff_turn=cutoff_turn,
        allowed_paths=allowed_paths,
        revoked_ids=revoked_ids,
        scoped_filter_active=scoped_filter_active,
        live_auth_checker=live_auth_checker,
        precomputed_vec_scores=precomputed_vec_scores,
        external_rank_scores=external_rank_scores,
    )
