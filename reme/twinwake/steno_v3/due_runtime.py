"""Request-local due retrieval over a store-scoped, authorized snapshot."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from datetime import date, datetime, time, tzinfo
from threading import Lock
from typing import Any, Iterable, Mapping

from .contracts import AuthorizedRecord, AuthorizedView
from .due_time_index import DueRowParser, DueTimeIndex, apply_due_time_boost


def due_enabled() -> bool:
    return os.getenv("STENO_DUE_INDEX_ENABLED", "1").strip().lower() not in {"0", "false", "off", "no"}


def daily_date(path: str, daily_dir: str) -> date | None:
    """Only a canonical calendar journal has a day; never infer it from mtime or a prose date."""
    prefix = daily_dir.replace("\\", "/").rstrip("/") + "/"
    if not path.startswith(prefix):
        return None
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:/[^/]+)?\.md", path[len(prefix):], re.I)
    if match:
        try:
            return date.fromisoformat(match[1])
        except ValueError:
            pass
    return None


def _local_stamp(timestamp: str | None, path: str, zone: tzinfo | None, daily_dir: str) -> datetime | None:
    if timestamp:
        try:
            stamp = datetime.fromisoformat(timestamp)
            if stamp.utcoffset() is None:
                return None
            return stamp.astimezone(zone)
        except (TypeError, ValueError, OverflowError):
            return None
    day = daily_date(path, daily_dir)
    return datetime.combine(day, time.min, tzinfo=zone) if day else None


def _row(rec: AuthorizedRecord, now: datetime, daily_dir: str):
    if rec.is_daily_index or rec.extra.get("_uncertain_timestamp"):
        return None
    timestamp = None if rec.extra.get("_path_date") else rec.timestamp
    if timestamp:
        # A multi-instant transcript does not prove when an individual utterance occurred.
        if rec.known_at and rec.known_at != timestamp and not rec.extra.get("_note_body"):
            return None
    elif rec.known_at or rec.user_text or rec.assistant_text:
        return None
    stamp = _local_stamp(timestamp, rec.path, now.tzinfo, daily_dir)
    if stamp is None or stamp > now or stamp.year in (1, 9999):
        return None
    return dict(
        id=rec.record_id,
        timestamp=stamp.isoformat(),
        turn=rec.turn or rec.start_line,
        date_only=not timestamp,
        user=rec.user_text,
        assistant=rec.assistant_text,
        text=rec.raw_text,
        supersedes_ids=rec.supersedes_ids,
        five4_target=rec.extra.get("five4_target"),
        five4_op=rec.extra.get("five4_op"),
    )


class DueSnapshotCache:
    """One immutable index per store. Rebuild when *visible* inputs change, not per query."""

    def __init__(self):
        self._lock = Lock()
        self._key = None
        self._index = None
        self._parser = DueRowParser()

    def prepare(self, raw_records: Iterable[Mapping[str, Any]], zone: tzinfo, daily_dir: str) -> None:
        """Warm pure row analysis only. No membership, time cutoff, or invalidation is decided here."""
        for rec in raw_records:
            extra = rec.get("extra") or {}
            timestamp = None if extra.get("_path_date") else rec.get("timestamp")
            stamp = _local_stamp(timestamp, str(rec.get("path") or ""), zone, daily_dir)
            if stamp is None:
                continue
            with self._lock:
                self._parser.prepare(
                    {
                        "timestamp": stamp.isoformat(),
                        "date_only": not timestamp,
                        "user": rec.get("user"),
                        "assistant": rec.get("assistant"),
                        "text": rec.get("text"),
                        "supersedes_ids": rec.get("supersedes_ids"),
                        "five4_target": extra.get("five4_target") or rec.get("five4_target"),
                        "five4_op": extra.get("five4_op") or rec.get("five4_op"),
                    }
                )

    def get(self, view: AuthorizedView, now: datetime, daily_dir: str) -> DueTimeIndex:
        key = (
            view.domain,
            view.auth_version,
            view.allowed_paths,
            view.scoped_filter_active,
            view.cutoff_turn,
            view.revoked_ids,
            daily_dir,
            now.date(),
            now.tzinfo,
            now.utcoffset(),
            # L0 has already applied the exact instant. Direct callers can pass a different cutoff.
            None if now == view.now else now.isoformat(),
            tuple(
                (
                    r.record_id,
                    r.source_version,
                    r.is_daily_index,
                    r.user_text,
                    r.assistant_text,
                    r.raw_text,
                    r.timestamp,
                    r.known_at,
                    r.path,
                    r.turn,
                    r.start_line,
                    r.extra.get("_uncertain_timestamp"),
                    r.extra.get("_path_date"),
                    r.extra.get("_note_body"),
                    r.supersedes_ids,
                    r.extra.get("five4_target"),
                    r.extra.get("five4_op"),
                )
                for r in view.records
            ),
        )
        with self._lock:
            if self._key != key:
                rows = [row for rec in view.records if (row := _row(rec, now, daily_dir)) is not None]
                index = DueTimeIndex()
                index.ingest_records(rows, parser=self._parser)
                self._index = index
                self._key = key
            return self._index


class DueRequest:
    """Only q0 gets the original date boost; never mutate cached evidence or other query scores."""

    def __init__(self, cache: DueSnapshotCache, now: datetime, daily_dir: str):
        self.cache = cache
        self.now = now
        self.daily_dir = daily_dir
        self.hits: set[str] = set()
        self.invalidated_ids: frozenset[str] = frozenset()

    def apply(self, view: AuthorizedView, query: str, scores: Mapping[str, float] | None, statuses):
        self.hits.clear()
        self.invalidated_ids = frozenset()
        if not view.records or self.now.year in (1, 9999):
            return view, scores
        index = self.cache.get(view, self.now, self.daily_dir)
        # Clockwork must respect the same snapshot even if no positive due hits remain.
        self.invalidated_ids = index.invalidated_ids
        ranked, clues = apply_due_time_boost(index, query, self.now, scores or {})
        for rid in list(clues):
            if statuses.get(rid) in ("cancelled", "superseded"):
                del clues[rid]
                if scores and rid in scores:
                    ranked[rid] = scores[rid]
                else:
                    ranked.pop(rid, None)
        if not clues:
            return view, scores
        self.hits = set(clues)
        records = tuple(
            replace(r, extra={**r.extra, "date_clue_text": clues[r.record_id], "_due_hit": True})
            if r.record_id in clues else r for r in view.records
        )
        return replace(view, records=records), ranked
