"""L0 Authorization, Time Cutoff, Revocation Gate, and Reliable Session Projection.

Enforces:
- Single authorized snapshot (`AuthorizedView`) for all downstream L1-L4 stages.
- Strict fail-closed filtering on allowed_paths, revoked_ids, cutoff_turn, timestamp <= now, known_at <= now.
- RouteA fix baked in natively: reliable session resolution (`session` -> `session_id` -> `metadata` -> `path`),
  returning `None` for unprovenanced items instead of fabricating `chunk_{tid}` or silently collapsing to UTC date.
- Live pre-commit revocation re-check for L4 Commit Gate.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import blake2b
from typing import Any, Iterable, Mapping, Sequence
from uuid import uuid4

try:
    import numpy as _np  # type: ignore
except Exception:  # pragma: no cover
    _np = None

from .contracts import (
    AuthorizedRecord,
    AuthorizedView,
    EvidenceItem,
    LiveAuthChecker,
    PipelineProfile,
)


def _clean_nonempty_str(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        s = value.strip()
        return s if s else None
    return None


def normalize_path(path: str | None) -> str:
    if not path or not isinstance(path, str):
        return ""
    return path.replace("\\", "/").strip()


def resolve_reliable_session(record: Mapping[str, Any]) -> str | None:
    """Resolve reliable session identity without fabricating synthetic chunk IDs (RouteA invariant)."""
    meta = record.get("metadata") if isinstance(record.get("metadata"), Mapping) else {}
    source = record.get("source") if isinstance(record.get("source"), Mapping) else {}
    for candidate in (
        source.get("session"),
        source.get("session_id"),
        record.get("session"),
        record.get("session_id"),
        meta.get("session"),
        meta.get("session_id"),
        source.get("path"),
        record.get("path"),
    ):
        cleaned = _clean_nonempty_str(candidate)
        if cleaned is not None:
            return normalize_path(cleaned) if ("/" in cleaned or "\\" in cleaned) else cleaned
    return None


def parse_iso_timestamp(value: Any, *, strict: bool = False) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        # Epoch ms or seconds
        try:
            sec = float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
            return datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            if strict:
                return None
            # Legacy timestamps may include a non-ISO suffix after YYYY-MM-DD.
            if len(s) >= 10:
                try:
                    dt = datetime.fromisoformat(s[:10])
                    return dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    return None
    return None


def compute_source_version(record_id: str, path: str, user_text: str, assistant_text: str, raw_text: str) -> str:
    h = blake2b(digest_size=10)
    h.update(record_id.encode("utf-8", errors="replace"))
    h.update(b"|")
    h.update(path.encode("utf-8", errors="replace"))
    h.update(b"|")
    h.update(user_text.encode("utf-8", errors="replace"))
    h.update(b"\x00")
    h.update(assistant_text.encode("utf-8", errors="replace"))
    h.update(b"\x00")
    h.update(raw_text.encode("utf-8", errors="replace"))
    return h.hexdigest()


def _is_daily_index(path: str) -> bool:
    p = normalize_path(path).lower()
    return p.endswith("/index.md") or "/daily_index" in p or p.endswith("daily_index.md")


def build_authorized_view(
    *,
    query: str,
    raw_records: Sequence[Mapping[str, Any]],
    now: datetime | str | None = None,
    cutoff_turn: int | None = None,
    domain: str = "default",
    auth_version: str = "v1",
    allowed_paths: Iterable[str] | None = None,
    revoked_ids: Iterable[str] | None = None,
    profile: PipelineProfile | None = None,
    scoped_filter_active: bool = False,
    live_auth_checker: LiveAuthChecker | None = None,
    request_id: str | None = None,
) -> AuthorizedView:
    """Freeze and authorize all candidate records once at L0."""
    now_dt = parse_iso_timestamp(now) or datetime.now(tz=timezone.utc)
    allowed_set = (
        frozenset(normalize_path(p) for p in allowed_paths if _clean_nonempty_str(p))
        if allowed_paths is not None
        else None
    )
    revoked_set = frozenset(str(x).strip() for x in (revoked_ids or ()) if str(x).strip())
    prof = profile or PipelineProfile()
    req_id = request_id or f"steno3-{uuid4().hex[:12]}"

    admitted: list[AuthorizedRecord] = []
    rejected: dict[str, str] = {}

    for idx, rec in enumerate(raw_records):
        rid = _clean_nonempty_str(rec.get("id") or rec.get("record_id") or rec.get("source_id")) or f"rec_{idx}"
        if rid in revoked_set or rec.get("revoked") is True or rec.get("_REVOKED") is True:
            rejected[rid] = "revoked"
            continue
        if rec.get("secret") is True or rec.get("_SECRET") is True:
            rejected[rid] = "secret_blocked"
            continue

        path = normalize_path(rec.get("path") or (rec.get("source") or {}).get("path") or "")
        if allowed_set is not None and path not in allowed_set:
            rejected[rid] = "path_not_authorized"
            continue

        turn_val = rec.get("turn")
        turn_int = int(turn_val) if isinstance(turn_val, int) and not isinstance(turn_val, bool) else None
        if cutoff_turn is not None:
            if turn_int is None:
                rejected[rid] = "missing_turn_under_cutoff"
                continue
            if turn_int > cutoff_turn:
                rejected[rid] = "after_cutoff_turn"
                continue

        raw_ts_obj = rec.get("timestamp")
        if raw_ts_obj is None:
            raw_ts_obj = rec.get("time")
        if raw_ts_obj is None:
            raw_ts_obj = rec.get("spoken_at")
        markdown = path.lower().endswith(".md")
        ts_dt = parse_iso_timestamp(raw_ts_obj, strict=markdown)
        if markdown and raw_ts_obj is not None and ts_dt is None:
            rejected[rid] = "invalid_timestamp"
            continue
        if ts_dt is not None and ts_dt > now_dt:
            rejected[rid] = "future_timestamp"
            continue
        ts_raw = _clean_nonempty_str(raw_ts_obj) or (ts_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if ts_dt is not None else None)

        raw_known_obj = rec.get("known_at")
        known_dt = parse_iso_timestamp(raw_known_obj, strict=markdown)
        if markdown and raw_known_obj is not None and known_dt is None:
            rejected[rid] = "invalid_known_at"
            continue
        if known_dt is not None and known_dt > now_dt:
            rejected[rid] = "future_known_at"
            continue
        known_raw = _clean_nonempty_str(raw_known_obj) or (known_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if known_dt is not None else None)

        user_text = str(rec.get("user") or rec.get("user_text") or "").strip()
        assistant_text = str(rec.get("assistant") or rec.get("assistant_text") or "").strip()
        raw_text = str(rec.get("text") or rec.get("raw_text") or "").strip()
        if not user_text and not assistant_text and not raw_text:
            rejected[rid] = "empty_content"
            continue

        start_line = int(rec.get("start_line") or rec.get("line") or 0)
        end_line = int(rec.get("end_line") or start_line)
        src_ver = _clean_nonempty_str(rec.get("source_version")) or compute_source_version(
            rid, path, user_text, assistant_text, raw_text
        )

        if live_auth_checker is not None:
            try:
                if not live_auth_checker(rid, path, src_ver):
                    rejected[rid] = "live_auth_denied"
                    continue
            except Exception:
                rejected[rid] = "live_auth_error"
                continue

        session_id = resolve_reliable_session(rec)
        entities = tuple(
            str(e).strip() for e in (rec.get("entity_keys") or rec.get("entities") or ()) if str(e).strip()
        )
        supersedes = tuple(
            str(s).strip() for s in (rec.get("supersedes_ids") or rec.get("supersedes") or ()) if str(s).strip()
        )
        emb_raw = rec.get("embedding")
        if _np is not None and isinstance(emb_raw, _np.ndarray):
            if emb_raw.ndim == 1 and emb_raw.shape[0] > 0 and emb_raw.dtype.kind in ("i", "u", "f"):
                if emb_raw.dtype == _np.float32 and not emb_raw.flags.writeable:
                    emb = emb_raw
                else:
                    arr = _np.array(emb_raw, dtype=_np.float32, copy=True)
                    arr.setflags(write=False)
                    emb = arr
            else:
                emb = None
        elif isinstance(emb_raw, (list, tuple)) and emb_raw:
            emb = tuple(float(x) for x in emb_raw)
        else:
            emb = None

        extra = dict(rec.get("extra") or {})
        for k in ("five4_op", "five4_item", "five4_target", "date_clue_text", "event_type", "channel_hint", "is_recent", "is_neighbor"):
            if k in rec and k not in extra:
                extra[k] = rec[k]

        admitted.append(
            AuthorizedRecord(
                record_id=rid,
                path=path,
                start_line=start_line,
                end_line=end_line,
                source_version=src_ver,
                session_id=session_id,
                turn=turn_int,
                timestamp=ts_raw,
                known_at=known_raw,
                user_text=user_text,
                assistant_text=assistant_text,
                raw_text=raw_text,
                entity_keys=entities,
                supersedes_ids=supersedes,
                embedding=emb,
                is_daily_index=bool(rec.get("is_daily_index")) or _is_daily_index(path),
                extra=extra,
            )
        )

    return AuthorizedView(
        request_id=req_id,
        domain=domain,
        query=query,
        now=now_dt,
        cutoff_turn=cutoff_turn,
        auth_version=auth_version,
        allowed_paths=allowed_set,
        revoked_ids=revoked_set,
        records=tuple(admitted),
        profile=prof,
        scoped_filter_active=scoped_filter_active,
        live_auth_checker=live_auth_checker,
        rejected_by_l0=rejected,
    )


def verify_commit_authorization(
    view: AuthorizedView,
    items: Sequence[EvidenceItem],
) -> tuple[bool, tuple[str, ...]]:
    """Pre-commit live authorization re-check (fail-closed against mid-request revocations)."""
    if view.live_auth_checker is None:
        return True, ()
    failed: list[str] = []
    for item in items:
        try:
            ok = view.live_auth_checker(item.span.root_id, item.span.path, item.span.source_version)
        except Exception:
            ok = False
        if not ok:
            failed.append(item.item_id)
    return (len(failed) == 0), tuple(failed)
