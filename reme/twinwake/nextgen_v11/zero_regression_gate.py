#!/usr/bin/env python3
"""Strict Zero-Regression Gate, Exact Top-6 User Verifier & Zero-Empty-Field Full-Chain Manifest.

Closes Milestone 3/4/5 audit requirements:
1. M3-P1-06 / M4-P1-09: Strict `zero_regression_passed = (losses == 0)` separated from
   `non_negative_delta = (wins >= losses)`, with explicit coverage accounting.
2. M4-P1-05 / M5-P1-01: Exact Top-6 User Protection verifier using `(role, turn_id, body_sha256)`
   multiset equality — ZERO `[:80]` prefix fallback!
3. M4-P1-08 / M5-P1-09: Zero-Empty-Field Full-Chain SHA-256 Manifest builder & verifier that
   rejects empty strings / empty dicts on required fields and re-hashes EVERY file on disk
   using relative POSIX paths (preventing basename collisions).
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple


def evaluate_zero_regression_gate(
    *,
    wins: int,
    losses: int,
    ties: int = 0,
    triggered_items: int | None = None,
) -> Dict[str, Any]:
    """Strict zero-regression gate: `zero_regression_passed` is STRICTLY `losses == 0`."""
    if isinstance(wins, bool) or isinstance(losses, bool) or isinstance(ties, bool):
        raise ValueError("wins, losses, ties must be integers, not bool")
    if wins < 0 or losses < 0 or ties < 0:
        raise ValueError("wins, losses, and ties must be non-negative integers")
    total = int(wins) + int(losses) + int(ties)
    trig = int(triggered_items) if triggered_items is not None else total
    return {
        "wins": int(wins),
        "losses": int(losses),
        "ties": int(ties),
        "total_items": total,
        "triggered_items": trig,
        "coverage_status": "covered" if trig > 0 else "uncovered_empty_trigger_set",
        "net_delta_count": int(wins - losses),
        "zero_regression_passed": (losses == 0),
        "non_negative_delta": (wins >= losses),
    }


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def verify_exact_top_k_user_protection(
    *,
    protected_user_slots: Sequence[Mapping[str, Any]],
    output_user_slots: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Exact Top-K User Protection verifier (Closes M4-P1-05 / M5-P1-01).

    Verifies exact `(role='user', turn_id, sha256(full_body))` multiset inclusion.
    NO `[:80]` prefix fallback and NO cross-role matching!
    """
    expected: Counter[Tuple[str, int, str]] = Counter()
    for s in protected_user_slots:
        role = str(s.get("role") or "user").strip().lower()
        tid = int(s["turn_id"])
        body_hash = _sha256_text(str(s.get("text") or ""))
        expected[(role, tid, body_hash)] += 1

    actual: Counter[Tuple[str, int, str]] = Counter()
    for s in output_user_slots:
        role = str(s.get("role") or "").strip().lower()
        if role != "user":
            continue
        tid = int(s["turn_id"])
        body_hash = _sha256_text(str(s.get("text") or ""))
        actual[(role, tid, body_hash)] += 1

    missing_items: List[Dict[str, Any]] = []
    missing_count = 0
    for key, req_cnt in sorted(expected.items()):
        got_cnt = actual.get(key, 0)
        if got_cnt < req_cnt:
            deficit = req_cnt - got_cnt
            missing_count += deficit
            missing_items.append(
                {
                    "role": key[0],
                    "turn_id": key[1],
                    "body_sha256_prefix": key[2][:16],
                    "expected_count": req_cnt,
                    "actual_count": got_cnt,
                }
            )

    return {
        "protected_ok": (missing_count == 0),
        "protected_total": sum(expected.values()),
        "missing_count": missing_count,
        "missing_items": missing_items,
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_strict_baseline_manifest(
    *,
    root_dir: Path,
    run_id: str,
    baseline_version: str,
    config_fingerprint: str,
    config_snapshot: Mapping[str, Any],
    files_by_section: Mapping[str, Sequence[Path]],
    metadata: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build a zero-empty-field SHA-256 MANIFEST covering every listed file by relative POSIX path."""
    root = Path(root_dir).resolve()
    if not run_id.strip():
        raise ValueError("run_id must be non-empty")
    if not baseline_version.strip():
        raise ValueError("baseline_version must be non-empty")
    if not config_fingerprint.strip():
        raise ValueError("config_fingerprint must be non-empty")
    if not config_snapshot:
        raise ValueError("config_snapshot must be non-empty")
    if not files_by_section:
        raise ValueError("files_by_section must be non-empty")

    sections: Dict[str, Dict[str, Dict[str, Any]]] = {}
    all_files_flat: Dict[str, str] = {}

    for sec_name, paths in sorted(files_by_section.items()):
        if not paths:
            raise ValueError(f"Manifest section `{sec_name}` cannot be empty")
        sec_entries: Dict[str, Dict[str, Any]] = {}
        for p in paths:
            rp = Path(p).resolve()
            if not rp.is_file():
                raise FileNotFoundError(f"Manifest target missing: {rp}")
            rel = rp.relative_to(root).as_posix()
            digest = sha256_file(rp)
            sec_entries[rel] = {
                "sha256": digest,
                "size_bytes": rp.stat().st_size,
            }
            all_files_flat[rel] = digest
        sections[sec_name] = dict(sorted(sec_entries.items()))

    body: Dict[str, Any] = {
        "manifest_schema_version": "nextgen-v11-strict-manifest-v1.0",
        "run_id": run_id,
        "baseline_version": baseline_version,
        "config_fingerprint": config_fingerprint,
        "config_snapshot": dict(config_snapshot),
        "sections": sections,
        "file_count": len(all_files_flat),
        "metadata": dict(metadata) if metadata else {"verification_mode": "strict_zero_empty_fields"},
    }
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=True).encode("utf-8")
    body["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return body


def _find_empty_fields(obj: Any, prefix: str = "") -> List[str]:
    empties: List[str] = []
    if isinstance(obj, Mapping):
        if len(obj) == 0:
            empties.append(prefix or "<root>")
        else:
            for k, v in obj.items():
                child = f"{prefix}.{k}" if prefix else str(k)
                empties.extend(_find_empty_fields(v, child))
    elif isinstance(obj, list):
        if len(obj) == 0:
            empties.append(prefix or "<list>")
        else:
            for idx, v in enumerate(obj):
                empties.extend(_find_empty_fields(v, f"{prefix}[{idx}]"))
    elif isinstance(obj, str):
        if not obj.strip():
            empties.append(prefix)
    elif obj is None:
        empties.append(prefix)
    return empties


_REQUIRED_MANIFEST_KEYS = (
    "manifest_schema_version",
    "run_id",
    "baseline_version",
    "config_fingerprint",
    "config_snapshot",
    "sections",
    "file_count",
    "metadata",
    "manifest_sha256",
)


def verify_strict_baseline_manifest(
    manifest: Mapping[str, Any],
    *,
    root_dir: Path,
    expected_config_snapshot: Mapping[str, Any] | None = None,
    expected_config_fingerprint: str | None = None,
) -> Dict[str, Any]:
    """Fail-closed verifier: rejects empty fields, tampered manifest_sha256, config drift, count mismatch, missing or modified files."""
    root = Path(root_dir).resolve()
    mismatches: List[str] = []

    for req_k in _REQUIRED_MANIFEST_KEYS:
        if req_k not in manifest:
            mismatches.append(f"missing_required_key:{req_k}")

    empty_fields = _find_empty_fields(manifest)
    for ef in empty_fields:
        mismatches.append(f"empty_field:{ef}")

    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    expected_msha = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    if manifest.get("manifest_sha256") != expected_msha:
        mismatches.append("manifest_sha256_tampered")

    # Verify config_snapshot internal fingerprint & optional live DEFAULT_CONFIG match (M6-P2-01)
    cfg_snap = manifest.get("config_snapshot")
    cfg_fp = manifest.get("config_fingerprint")
    if isinstance(cfg_snap, Mapping) and cfg_snap:
        recomputed_cfg_fp = hashlib.sha256(
            json.dumps(dict(cfg_snap), sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if cfg_fp != recomputed_cfg_fp:
            mismatches.append("config_fingerprint_mismatch_with_snapshot")
        if expected_config_snapshot is not None and dict(cfg_snap) != dict(expected_config_snapshot):
            mismatches.append("config_snapshot_mismatch_with_live_default_config")
    if expected_config_fingerprint is not None and cfg_fp != expected_config_fingerprint:
        mismatches.append("config_fingerprint_mismatch_with_live_default_config")

    sections = manifest.get("sections") or {}
    verified_files = 0
    listed_rels: set[str] = set()
    if not isinstance(sections, Mapping) or not sections:
        mismatches.append("missing_sections")
    else:
        for sec_name, sec_map in sections.items():
            if not isinstance(sec_map, Mapping) or not sec_map:
                mismatches.append(f"empty_section:{sec_name}")
                continue
            for rel_path, meta in sec_map.items():
                listed_rels.add(str(rel_path))
                expected_h = str((meta or {}).get("sha256") or "")
                expected_sz = (meta or {}).get("size_bytes")
                target = (root / rel_path).resolve()
                try:
                    target.relative_to(root)
                except ValueError:
                    mismatches.append(f"path_outside_root:{rel_path}")
                    continue
                if not target.is_file():
                    mismatches.append(f"missing_file:{rel_path}")
                    continue
                actual_h = sha256_file(target)
                actual_sz = target.stat().st_size
                if actual_h != expected_h:
                    mismatches.append(f"sha256_mismatch:{rel_path}")
                elif expected_sz is not None and actual_sz != int(expected_sz):
                    mismatches.append(f"size_mismatch:{rel_path}")
                else:
                    verified_files += 1

    declared_fc = manifest.get("file_count")
    if isinstance(declared_fc, bool) or not isinstance(declared_fc, int) or declared_fc != len(listed_rels):
        mismatches.append(f"file_count_mismatch:declared={declared_fc!r},listed={len(listed_rels)}")

    return {
        "verified": (len(mismatches) == 0),
        "status": "ALL_FILES_VERIFIED" if len(mismatches) == 0 else "VERIFICATION_FAILED",
        "verified_files": verified_files,
        "declared_file_count": declared_fc,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }
