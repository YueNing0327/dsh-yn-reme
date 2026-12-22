#!/usr/bin/env python3
"""Strict Bi-Temporal Fail-Closed Episodic Frame V3.1 (Closes M5-P0-01 / M4-P0-02).

Hard security guarantees in V3.1 (ZERO fallback, true fail-closed):
1. COMPLETELY REMOVES the `else [tid]` fallback in `enrich_frames_v31_failclosed`:
   - Any frame missing `source_turn_ids`, having `source_turn_ids == []`, having non-list/tuple
     or non-integer elements (including bools), or omitting its own `turn_id` from
     `source_turn_ids` is HARD-REJECTED (`enrichment_verified = False`, dropped from verified
     output, never allowed to reach downstream filtering/rendering).
   - Optionally raises `ValueError` if `strict_raise=True`.
2. STRICT bi-temporal validation with ZERO cross-field backfill:
   - `known_at` is read EXCLUSIVELY from `t.get("known_at")` (NEVER backfilled from `spoken_at` or `time`).
   - `spoken_at` is read from `t.get("spoken_at")` (or BEAM's `t.get("time")` when `spoken_at` is absent),
     NEVER backfilled from `known_at`.
   - Missing or non-positive `known_at` or `spoken_at` on the main turn OR any source turn
     (including reconstructed short-referential `prev_tid`) sets `enrichment_verified = False`
     and HARD-REJECTS the frame.
3. STRICT `now_utc_us` enforcement:
   - `now_utc_us=None`, bool, non-int, or `<= 0` immediately rejects ALL frames and returns
     `base_memory_text` byte-identically (`changed=False`).
4. Alignment with `src/config.py` (Closes M5-P1-08):
   - `EpisodicFrameV31Config` defaults `enable_eo_frames = False` and `enable_sum_frames = False`
     (matching `DEFAULT_CONFIG`; no hardcoded `True` overriding defaults).

100% self-contained pure Python stdlib, deterministic, zero network calls.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

MODULE_VERSION = "episodic-frame-v3.1-true-failclosed"
BUDGET_TOKENS = 4500
MAX_SKELETON_TOKENS = 1100

_SHORT_REF_RE = re.compile(
    r"\b(?:it|its|that|this|these|those|them|they|he|she|one|former|latter|above|previous|yes|yeah|sure|ok|okay)\b",
    re.IGNORECASE,
)

_EO_EN_RE = re.compile(
    r"\b(?:chronological|chronologically|earliest\s+to\s+latest|order\s+of\s+events|in\s+order|timeline\s+of|sequence\s+of)\b",
    re.IGNORECASE,
)
_EO_ZH_RE = re.compile(r"(?:时间顺序|先后顺序|按时间排列|从早到晚|事件顺序)")
_SUM_EN_RE = re.compile(r"\b(?:summarize|summary|overview\s+of\s+all|recap\s+everything)\b", re.IGNORECASE)
_SUM_ZH_RE = re.compile(r"(?:总结|概括|梳理全部|回顾全部)")


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def parse_utc_us_strict(raw: Any) -> int:
    """Strictly parse an ISO-8601 timestamp, datetime, or positive int microseconds. Returns 0 on failure."""
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, int):
        return raw if raw > 0 else 0
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        us = int(round(dt.astimezone(timezone.utc).timestamp() * 1_000_000))
        return us if us > 0 else 0
    s = str(raw).strip()
    if not s:
        return 0
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        us = int(round(dt.astimezone(timezone.utc).timestamp() * 1_000_000))
        return us if us > 0 else 0
    except Exception:
        return 0


def detect_channel_nl(question: str) -> str:
    """Pure-NL channel detector (zero benchmark category peeking)."""
    q = str(question or "")
    if _EO_EN_RE.search(q) or _EO_ZH_RE.search(q):
        return "eo"
    if _SUM_EN_RE.search(q) or _SUM_ZH_RE.search(q):
        return "sum"
    return "none"


@dataclass(frozen=True)
class EpisodicFrameV31Config:
    """Explicit V3.1 configuration aligned with `DEFAULT_CONFIG` (both switches OFF by default)."""

    module_version: str = MODULE_VERSION
    enable_eo_frames: bool = False
    enable_sum_frames: bool = False
    budget_tokens: int = BUDGET_TOKENS
    max_skeleton_tokens: int = MAX_SKELETON_TOKENS

    def __post_init__(self) -> None:
        if self.enable_sum_frames:
            raise ValueError("enable_sum_frames is locked to False in nextgen_v11_baseline (M4-P1-10)")

    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def enrich_frames_v31_failclosed(
    frames: Sequence[Mapping[str, Any]],
    turns: Sequence[Mapping[str, Any]],
    *,
    strict_raise: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """True Fail-Closed V3.1 Enrichment (Closes M5-P0-01).

    HARD REJECTION RULES (NEVER sets `enrichment_verified = True`, NEVER falls back to `[tid]`):
      1. `turn_id` missing or not a strict int -> REJECTED.
      2. `source_turn_ids` missing, `None`, not a `list` (strict JSON list-only; rejects `tuple`), or empty `[]` -> REJECTED.
      3. Any element of `source_turn_ids` is not a strict int (e.g. bool/str/None) -> REJECTED.
      4. `turn_id` not present in `source_turn_ids` -> REJECTED.
      5. Main turn or ANY source turn (including reconstructed short-ref `prev_tid`) has
         missing/invalid `known_at` (`<= 0`) or `spoken_at` (`<= 0`) -> REJECTED.

    Rejected frames are dropped from the returned verified list (and counted in stats).
    If `strict_raise=True`, raises `ValueError` on the first rejected frame.
    """
    prev_tid_by_tid: Dict[int, int] = {}
    known_us_by_tid: Dict[int, int] = {}
    spoken_us_by_tid: Dict[int, int] = {}

    prev_sess: Optional[str] = None
    prev_user = ""
    prev_tid: Optional[int] = None

    for t in turns:
        if not _is_strict_int(t.get("id")):
            continue
        tid = int(t["id"])
        sess = str(t.get("session") or t.get("session_id") or "")
        u_txt = str(t.get("user") or "").strip()

        # STRICT: known_at NEVER falls back to time/spoken_at; spoken_at NEVER falls back to known_at!
        raw_spoken = t.get("spoken_at") if t.get("spoken_at") is not None else t.get("time")
        sp_us = parse_utc_us_strict(raw_spoken)
        kn_us = parse_utc_us_strict(t.get("known_at"))
        spoken_us_by_tid[tid] = sp_us
        known_us_by_tid[tid] = kn_us

        if (
            prev_tid is not None
            and sess == prev_sess
            and prev_user
            and len(u_txt.split()) <= 20
            and _SHORT_REF_RE.search(u_txt)
        ):
            prev_tid_by_tid[tid] = prev_tid

        prev_sess = sess
        prev_user = u_txt
        prev_tid = tid

    verified_out: List[Dict[str, Any]] = []
    short_ref_count = 0
    rejected_invalid_tid = 0
    rejected_missing_or_empty_sources = 0
    rejected_invalid_source_type = 0
    rejected_missing_self_tid = 0
    rejected_missing_timestamps = 0

    for f in frames:
        row = dict(f)
        raw_tid = row.get("turn_id")
        if not _is_strict_int(raw_tid):
            rejected_invalid_tid += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame rejected: invalid turn_id={raw_tid!r}")
            continue
        tid = int(raw_tid)

        # M5-P0-01 HARD CLOSURE: ZERO `else [tid]` fallback!
        if "source_turn_ids" not in row or row.get("source_turn_ids") is None:
            rejected_missing_or_empty_sources += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: missing source_turn_ids")
            continue

        raw_srcs = row.get("source_turn_ids")
        if not isinstance(raw_srcs, list):
            rejected_invalid_source_type += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: source_turn_ids must be list")
            continue

        if len(raw_srcs) == 0:
            rejected_missing_or_empty_sources += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: empty source_turn_ids=[]")
            continue

        if any(not _is_strict_int(x) for x in raw_srcs):
            rejected_invalid_source_type += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: non-int element in source_turn_ids")
            continue

        existing_srcs: List[int] = [int(x) for x in raw_srcs]
        if tid not in existing_srcs:
            rejected_missing_self_tid += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: turn_id not in source_turn_ids={existing_srcs}")
            continue

        # Deterministically attach short-referential predecessor turn
        if tid in prev_tid_by_tid:
            p_tid = prev_tid_by_tid[tid]
            if p_tid not in existing_srcs:
                existing_srcs = [p_tid] + existing_srcs
            short_ref_count += 1

        srcs_sorted = sorted(set(existing_srcs))
        sp_main = spoken_us_by_tid.get(tid, 0)
        kn_main = known_us_by_tid.get(tid, 0)
        src_kn_map = {str(s_tid): known_us_by_tid.get(s_tid, 0) for s_tid in srcs_sorted}
        src_sp_map = {str(s_tid): spoken_us_by_tid.get(s_tid, 0) for s_tid in srcs_sorted}

        # Strict bi-temporal completeness check at enrichment boundary
        if (
            sp_main <= 0
            or kn_main <= 0
            or any(v <= 0 for v in src_kn_map.values())
            or any(v <= 0 for v in src_sp_map.values())
        ):
            rejected_missing_timestamps += 1
            row["enrichment_verified"] = False
            if strict_raise:
                raise ValueError(f"Frame turn_id={tid} rejected: missing/invalid known_at or spoken_at")
            continue

        row["source_turn_ids"] = srcs_sorted
        row["spoken_at_utc_us"] = sp_main
        row["known_at_utc_us"] = kn_main
        row["source_known_at_utc_us"] = src_kn_map
        row["source_spoken_at_utc_us"] = src_sp_map
        row["enrichment_verified"] = True
        verified_out.append(row)

    total_rejected = (
        rejected_invalid_tid
        + rejected_missing_or_empty_sources
        + rejected_invalid_source_type
        + rejected_missing_self_tid
        + rejected_missing_timestamps
    )
    return verified_out, {
        "input_frames": len(frames),
        "verified_frames": len(verified_out),
        "rejected_frames": total_rejected,
        "rejected_invalid_tid": rejected_invalid_tid,
        "rejected_missing_or_empty_sources": rejected_missing_or_empty_sources,
        "rejected_invalid_source_type": rejected_invalid_source_type,
        "rejected_missing_self_tid": rejected_missing_self_tid,
        "rejected_missing_timestamps": rejected_missing_timestamps,
        "short_ref_multi_source_frames": short_ref_count,
    }


def filter_eligible_frames_v31_failclosed(
    frames: Sequence[Mapping[str, Any]],
    *,
    auth_tid_set: Set[int],
    ordinal_map: Mapping[int, Any],
    now_utc_us: Optional[int],
    expected_domain: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Strict 6-Rule Fail-Closed Bi-Temporal & Multi-Source Filter (V3.1)."""
    stats = {
        "rejected_missing_now_utc_us": 0,
        "rejected_unenriched_frame": 0,
        "rejected_missing_source_turn_ids": 0,
        "rejected_source_turn_unauth": 0,
        "rejected_missing_source_ts_map": 0,
        "rejected_missing_or_future_ts": 0,
        "multi_source_frames_verified": 0,
        "accepted_frames": 0,
    }

    # RULE 1: NEVER skip temporal check when now_utc_us is None, bool, non-int, or <= 0
    if not _is_strict_int(now_utc_us) or int(now_utc_us) <= 0:  # type: ignore[arg-type]
        stats["rejected_missing_now_utc_us"] = len(frames)
        return [], stats
    now_us = int(now_utc_us)  # type: ignore[arg-type]

    out: List[Dict[str, Any]] = []
    seen_tids: Set[int] = set()

    for f in frames:
        if expected_domain is not None and str(f.get("domain") or "") != expected_domain:
            continue
        if str(f.get("actor") or "user").lower() != "user":
            continue
        raw_tid = f.get("turn_id")
        if not _is_strict_int(raw_tid):
            stats["rejected_missing_source_turn_ids"] += 1
            continue
        tid = int(raw_tid)
        if tid in seen_tids:
            continue

        # RULE 2: Must have passed strict enrichment
        if f.get("enrichment_verified") is not True:
            stats["rejected_unenriched_frame"] += 1
            continue

        # RULE 3: Explicit non-empty strict-int list source_turn_ids containing self tid (M6-P2-04: rejects tuple)
        raw_srcs = f.get("source_turn_ids")
        if not isinstance(raw_srcs, list) or not raw_srcs or any(not _is_strict_int(x) for x in raw_srcs):
            stats["rejected_missing_source_turn_ids"] += 1
            continue
        src_tids = [int(x) for x in raw_srcs]
        if tid not in src_tids:
            stats["rejected_missing_source_turn_ids"] += 1
            continue

        # RULE 4: EVERY source turn must be authorized and present in ordinal_map
        if any((s not in auth_tid_set or s not in ordinal_map) for s in src_tids):
            stats["rejected_source_turn_unauth"] += 1
            continue

        # RULE 5: Frame-level bi-temporal timestamps strictly in (0, now_us]
        sp_us = parse_utc_us_strict(f.get("spoken_at_utc_us"))
        kn_us = parse_utc_us_strict(f.get("known_at_utc_us"))
        if sp_us <= 0 or kn_us <= 0 or sp_us > now_us or kn_us > now_us:
            stats["rejected_missing_or_future_ts"] += 1
            continue

        # RULE 6: Per-source known_at AND spoken_at maps mandatory and strictly in (0, now_us]
        src_kn_map = f.get("source_known_at_utc_us")
        src_sp_map = f.get("source_spoken_at_utc_us")
        if not isinstance(src_kn_map, Mapping) or not isinstance(src_sp_map, Mapping):
            stats["rejected_missing_source_ts_map"] += 1
            continue

        missing_map_entry = False
        ts_invalid = False
        norm_src_kn_map: Dict[str, int] = {}
        norm_src_sp_map: Dict[str, int] = {}
        for s in src_tids:
            kn_raw = src_kn_map.get(str(s), src_kn_map.get(s))
            sp_raw = src_sp_map.get(str(s), src_sp_map.get(s))
            if kn_raw is None or sp_raw is None:
                missing_map_entry = True
                break
            s_kn = parse_utc_us_strict(kn_raw)
            s_sp = parse_utc_us_strict(sp_raw)
            if s_kn <= 0 or s_kn > now_us or s_sp <= 0 or s_sp > now_us:
                ts_invalid = True
                break
            norm_src_kn_map[str(s)] = s_kn
            norm_src_sp_map[str(s)] = s_sp

        if missing_map_entry:
            stats["rejected_missing_source_ts_map"] += 1
            continue
        if ts_invalid:
            stats["rejected_missing_or_future_ts"] += 1
            continue

        body = str(f.get("frame_body") or "").strip()
        if not body:
            continue

        if len(set(src_tids)) > 1:
            stats["multi_source_frames_verified"] += 1
        seen_tids.add(tid)
        row = dict(f)
        row["source_turn_ids"] = sorted(set(src_tids))
        # M6-P1-04: Normalize frame-level & per-source timestamps to strict int microseconds
        row["spoken_at_utc_us"] = sp_us
        row["known_at_utc_us"] = kn_us
        row["source_known_at_utc_us"] = norm_src_kn_map
        row["source_spoken_at_utc_us"] = norm_src_sp_map
        out.append(row)

    out.sort(key=lambda r: (int(r["spoken_at_utc_us"]), int(r["turn_id"])))
    stats["accepted_frames"] = len(out)
    return out, stats


def enhance_packet_with_episodic_frames_v31(
    *,
    base_memory_text: str,
    question: str,
    now_utc_us: Optional[int],
    frames: Sequence[Mapping[str, Any]],
    auth_tid_set: Set[int],
    ordinal_map: Mapping[int, Any],
    count_tokens: Callable[[str], int],
    turns: Optional[Sequence[Mapping[str, Any]]] = None,
    expected_domain: Optional[str] = None,
    cfg: EpisodicFrameV31Config = EpisodicFrameV31Config(),
) -> Dict[str, Any]:
    """Unified non-bypassable V3.1 entry point (default OFF via `EpisodicFrameV31Config`).

    - When `cfg.enable_eo_frames=False` (default), returns `base_memory_text` byte-identically.
    - When `turns` is provided, runs `enrich_frames_v31_failclosed` first (ZERO `[tid]` fallback).
    - On ANY fail-closed condition, returns `base_memory_text` byte-identically (`changed=False`).
    """
    channel = detect_channel_nl(question)
    base_tok = int(count_tokens(base_memory_text))

    def _fallback(
        mode: str,
        filter_stats: Optional[Dict[str, int]] = None,
        enrich_stats: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        return {
            "channel": channel,
            "changed": False,
            "mode": mode,
            "memory_text": base_memory_text,
            "memory_tokens": base_tok,
            "selected_turn_ids": [],
            "selected_source_turn_ids": [],
            "eligible_frames": 0,
            "enrichment_stats": enrich_stats or {},
            "closure_filter_stats": filter_stats or {},
        }

    if channel == "eo" and not cfg.enable_eo_frames:
        return _fallback("eo_disabled_by_config")
    if channel == "sum" and not cfg.enable_sum_frames:
        return _fallback("sum_disabled_by_config")
    if channel not in ("eo", "sum"):
        return _fallback("non_target_channel_passthrough")

    enrich_stats: Dict[str, int] = {}
    working_frames: Sequence[Mapping[str, Any]] = frames
    if turns is not None:
        working_frames, enrich_stats = enrich_frames_v31_failclosed(frames, turns)

    verified, filter_stats = filter_eligible_frames_v31_failclosed(
        working_frames,
        auth_tid_set=auth_tid_set,
        ordinal_map=ordinal_map,
        now_utc_us=now_utc_us,
        expected_domain=expected_domain,
    )
    if not verified:
        reason = (
            "fail_closed_invalid_now_utc_us"
            if filter_stats["rejected_missing_now_utc_us"] > 0
            else "fail_closed_no_eligible_frames"
        )
        return _fallback(reason, filter_stats, enrich_stats)

    header = "[Episodic Timeline Skeleton]"
    lines = [header]
    selected_tids: List[int] = []
    selected_sources: Set[int] = set()

    for f in verified:
        dt_str = datetime.fromtimestamp(int(f["spoken_at_utc_us"]) / 1_000_000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        cand_line = f"- [{dt_str} T{int(f['turn_id'])}] {str(f['frame_body']).strip()}"
        cand_skel = "\n".join(lines + [cand_line])
        if int(count_tokens(cand_skel)) > cfg.max_skeleton_tokens:
            break
        lines.append(cand_line)
        selected_tids.append(int(f["turn_id"]))
        selected_sources.update(int(s) for s in f["source_turn_ids"])

    if not selected_tids:
        return _fallback("fail_closed_skeleton_budget", filter_stats, enrich_stats)

    skel_block = "\n".join(lines)
    candidate_mem = f"{skel_block}\n\n{base_memory_text}" if base_memory_text else skel_block
    cand_tok = int(count_tokens(candidate_mem))
    if cand_tok > cfg.budget_tokens:
        return _fallback("fail_closed_total_budget_exceeded", filter_stats, enrich_stats)

    return {
        "channel": channel,
        "changed": (candidate_mem != base_memory_text),
        "mode": f"{channel}_episodic_frame_v31_failclosed",
        "memory_text": candidate_mem,
        "memory_tokens": cand_tok,
        "selected_turn_ids": selected_tids,
        "selected_source_turn_ids": sorted(selected_sources),
        "eligible_frames": len(verified),
        "enrichment_stats": enrich_stats,
        "closure_filter_stats": filter_stats,
    }
