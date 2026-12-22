#!/usr/bin/env python3
"""Independent SQLite Judge Receipt Full Recomputation Auditor (Default-ON Green-Frozen).

Closes M3-P0-02 / M4-P0-03 / M6-P0-01:
  - Connects read-only (`mode=ro`) to `ab_receipts.sqlite`, binds EVERY judge subtask receipt
    to its parent `(order_num, wire_sha)` answer task, verifies zero unattributed receipts,
    zero duplicate units, zero extra units, zero mixed rounds, and zero incomplete tasks.
  - Enforces strict non-empty inputs (non-empty expected orders, non-empty arms, non-empty
    answer/judge/per_item sets) and 4-way bidirectional coverage:
      expected_orders == actual_answer_orders == actual_per_item_orders
      actual_answer_ow_keys == actual_per_item_ow_keys
      actual_answer_call_ids == actual_per_item_call_ids
  - Strictly validates ALL numeric scores (raw judge unit scores, recomputed scores, and
    stored per-item scores) with `math.isfinite(val)` and `0.0 <= val <= 1.0`, rejecting
    `"NaN"`, `float("nan")`, `inf`, `-inf`, `None`, and `bool`.
  - Counts `judge_subtask_receipts_consumed` strictly from verified judge units that actually
    participated in valid, completed score recomputation.
  - Distinguishes the built-in deterministic mean rubric scorer (`default_rubric_scorer`)
    from an externally supplied official BEAM scorer adapter (`scorer_fn`).
  - Built-in deterministic tamper negative test suite (`run_tamper_negative_tests`):
      1. Judge receipt score tamper -> MUST catch (`mismatches >= 1`).
      2. Per-item final score tamper (preserving answer metadata) -> MUST catch (`mismatches >= 1`).
      3. Foreign-round receipt injection -> MUST catch (`mixed_round_violations >= 1`).

100% pure Python stdlib, deterministic, zero network calls.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

AUDITOR_VERSION = "judge-receipt-auditor-v2.3-baseline-m6r3-hardened"
MAX_SAFE_ORDER_INT = 10**12
MAX_ID_STR_LEN = 256
_LONG_DIGIT_RUN_RE = re.compile(r"\d{13,}")
_ANS_NATIVE_CID_RE = re.compile(r"^ans:([^:]+):(\d+):([0-9a-fA-F]+)$")
_ANS_CUSTOM_CID_RE = re.compile(r"^answer_(\d+)$")
_JUDGE_CID_RE = re.compile(r"^jdg:([^:]+):(\d+):([0-9a-f]+):([a-z0-9]+)$")
VALID_SUCCESS_STATUSES = frozenset({"ok", "done", "completed", "success"})
VALID_ANSWER_FINISHES = frozenset({"stop", "length"})
VALID_JUDGE_FINISHES = frozenset({"stop"})


def _is_strict_int(val: Any) -> bool:
    return type(val) is int


def _parse_strict_order_int(val: Any) -> Optional[int]:
    """Strictly accept only non-bool int in [0, 10**12]; prevents 4300-digit int->str ValueError."""
    if type(val) is not int:
        return None
    if val < 0 or val > MAX_SAFE_ORDER_INT:
        return None
    return val


def _is_valid_wire_sha(val: Any) -> bool:
    """Strictly accept only non-empty str with stripped length in [1, 256]."""
    return isinstance(val, str) and 1 <= len(val.strip()) <= MAX_ID_STR_LEN


def _validate_answer_call_id(
    cid: Any,
    *,
    order_num: int,
    round_id: str,
    wire_sha: str,
) -> Tuple[bool, str]:
    """Independently validate answer call_id length, digit runs, and native/custom format alignment."""
    if not isinstance(cid, str) or not cid.strip():
        return False, "malformed_answer_call_id_empty"
    if len(cid) > MAX_ID_STR_LEN:
        return False, "malformed_answer_call_id_length"
    if _LONG_DIGIT_RUN_RE.search(cid):
        return False, "malformed_answer_call_id_digit_run"
    if cid.startswith("ans:"):
        m = _ANS_NATIVE_CID_RE.match(cid)
        if not m:
            return False, "malformed_answer_call_id_format"
        cid_rnd, cid_order_s, cid_wire_prefix = m.groups()
        if not (1 <= len(cid_order_s) <= 12):
            return False, "malformed_answer_call_id_order_length"
        cid_order = _parse_strict_order_int(int(cid_order_s))
        if (
            cid_order is None
            or cid_order != order_num
            or cid_rnd != round_id
            or not wire_sha.startswith(cid_wire_prefix)
        ):
            return False, "malformed_answer_call_id_mismatch"
    elif cid.startswith("answer_"):
        m_custom = _ANS_CUSTOM_CID_RE.match(cid)
        if not m_custom:
            return False, "malformed_answer_call_id_format"
        digits = m_custom.group(1)
        if not (1 <= len(digits) <= 12):
            return False, "malformed_answer_call_id_order_length"
        cid_order = _parse_strict_order_int(int(digits))
        if cid_order is None or cid_order != order_num:
            return False, "malformed_answer_call_id_mismatch"
    return True, ""


def _is_strict_ok(val: Any) -> bool:
    """Strictly accept only `True` or integer `1`; reject `'0'`, `0`, `False`, `None`, `'1'`, `'true'`."""
    return val is True or (type(val) is int and val == 1)


def _is_valid_receipt_status(val: Any) -> bool:
    return isinstance(val, str) and val.strip().lower() in VALID_SUCCESS_STATUSES


def _is_valid_answer_finish(val: Any) -> bool:
    return isinstance(val, str) and val.strip().lower() in VALID_ANSWER_FINISHES


def _is_valid_judge_finish(val: Any) -> bool:
    return isinstance(val, str) and val.strip().lower() in VALID_JUDGE_FINISHES


def _is_valid_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_valid_sequence_container(val: Any) -> bool:
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray))


def _parse_strict_unit_score(raw: Any, *, min_val: float = 0.0, max_val: float = 1.0) -> Optional[float]:
    """Strictly parse a finite float score in [min_val, max_val]; rejects None, bool, NaN, inf, overflow."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(val):
        return None
    if val < min_val or val > max_val:
        return None
    return val


def _validate_answer_receipt_contract(ans_rec: Mapping[str, Any]) -> Tuple[bool, str]:
    """Validate answer receipt `ok`, `status`, `finish`, and non-empty `text` (M6R-P0-01)."""
    if not _is_strict_ok(ans_rec.get("ok")):
        return False, "invalid_answer_ok"
    if not _is_valid_receipt_status(ans_rec.get("status")):
        return False, "invalid_answer_status"
    if not _is_valid_answer_finish(ans_rec.get("finish")):
        return False, "invalid_answer_finish"
    if not _is_valid_nonempty_str(ans_rec.get("text")):
        return False, "empty_answer_text"
    return True, ""


def _validate_judge_receipt_contract(jdg_rec: Mapping[str, Any]) -> Tuple[bool, Optional[float], str]:
    """Validate raw judge receipt `ok`, `status`, `finish`, non-empty JSON `text`, and finite `[0,1]` score."""
    raw_ok = jdg_rec.get("raw_ok", jdg_rec.get("ok"))
    if not _is_strict_ok(raw_ok):
        return False, None, "invalid_judge_ok"
    if not _is_valid_receipt_status(jdg_rec.get("status")):
        return False, None, "invalid_judge_status"
    if not _is_valid_judge_finish(jdg_rec.get("finish")):
        return False, None, "invalid_judge_finish"
    raw_text = jdg_rec.get("text")
    if not _is_valid_nonempty_str(raw_text):
        return False, None, "empty_judge_text"
    try:
        obj = json.loads(raw_text)
    except Exception:
        return False, None, "unparseable_judge_json"
    if not isinstance(obj, Mapping) or "score" not in obj:
        return False, None, "missing_judge_score"
    parsed = _parse_strict_unit_score(obj["score"], min_val=0.0, max_val=1.0)
    if parsed is None:
        return False, None, "invalid_judge_score"
    return True, parsed, ""


def default_rubric_scorer(
    task: Mapping[str, Any],
    task_receipts: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """Self-contained deterministic rubric mean scorer (test/baseline contract; distinct from external BEAM scorer)."""
    raw_rubric = task.get("rubric")
    if (
        not isinstance(raw_rubric, list)
        or not raw_rubric
        or not all(isinstance(item, str) and bool(item.strip()) for item in raw_rubric)
    ):
        return {
            "done": False,
            "score": None,
            "blocked": ["empty_rubric"],
            "next": [],
            "consumed_units": [],
            "extra_units": sorted(task_receipts.keys()),
        }
    rubric = list(raw_rubric)

    expected_units: List[str] = [f"r{idx}" for idx in range(len(rubric))]
    expected_unit_set: Set[str] = set(expected_units)
    extra_units: List[str] = sorted(u for u in task_receipts.keys() if u not in expected_unit_set)

    scores: List[float] = []
    consumed_units: List[str] = []
    missing_units: List[str] = []
    for unit in expected_units:
        rec = task_receipts.get(unit)
        if rec is None or not isinstance(rec, Mapping):
            missing_units.append(unit)
            continue
        ok_valid, val, reason = _validate_judge_receipt_contract(rec)
        if not ok_valid or val is None:
            return {
                "done": False,
                "score": None,
                "blocked": [f"{reason}:{unit}"],
                "next": [],
                "consumed_units": [],
                "extra_units": extra_units,
            }
        scores.append(val)
        consumed_units.append(unit)

    if missing_units:
        return {
            "done": False,
            "score": None,
            "blocked": [],
            "next": missing_units,
            "consumed_units": [],
            "extra_units": extra_units,
        }

    if extra_units:
        return {
            "done": False,
            "score": None,
            "blocked": [f"extra_units:{','.join(extra_units)}"],
            "next": [],
            "consumed_units": [],
            "extra_units": extra_units,
        }

    mean_score = sum(scores) / len(scores)
    if not math.isfinite(mean_score) or mean_score < 0.0 or mean_score > 1.0:
        return {
            "done": False,
            "score": None,
            "blocked": ["non_finite_mean_score"],
            "next": [],
            "consumed_units": [],
            "extra_units": extra_units,
        }

    return {
        "done": True,
        "score": mean_score,
        "blocked": [],
        "next": [],
        "consumed_units": consumed_units,
        "extra_units": [],
    }


def load_sqlite_receipts_ro(sqlite_path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Strictly read-only SQLite loader (`mode=ro`)."""
    uri = f"file:{Path(sqlite_path).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        ans_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT call_id, phase, round, order_num, wire_sha, unit, status, ok, finish, text "
                "FROM calls WHERE phase='answer' ORDER BY order_num, call_id"
            ).fetchall()
        ]
        jdg_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT call_id, phase, round, order_num, wire_sha, unit, status, ok, finish, text "
                "FROM calls WHERE phase='judge' ORDER BY order_num, call_id"
            ).fetchall()
        ]
    finally:
        conn.close()
    return ans_rows, jdg_rows


def verify_judge_receipts_in_memory(
    *,
    ans_rows: Sequence[Mapping[str, Any]],
    jdg_rows: Sequence[Mapping[str, Any]],
    per_item: Sequence[Mapping[str, Any]],
    rubrics_by_order: Mapping[int, Sequence[str]],
    expected_orders: Optional[Sequence[int]] = None,
    arms: Sequence[str] = ("arm_a", "arm_b"),
    scorer_fn: Callable[[Mapping[str, Any], Mapping[str, Mapping[str, Any]]], Dict[str, Any]] = default_rubric_scorer,
    score_tol: float = 1e-12,
) -> Dict[str, Any]:
    """Independent full recomputation and 4-way bidirectional coverage verifier (M6-P0-01 / M6R hardened)."""
    failure_reasons: List[str] = []

    safe_score_tol = 0.0
    score_tol_ok = False
    if type(score_tol) is not bool and isinstance(score_tol, (int, float)):
        try:
            tol_f = float(score_tol)
        except (TypeError, ValueError, OverflowError):
            tol_f = float("nan")
        if math.isfinite(tol_f) and 0.0 <= tol_f <= 1.0:
            safe_score_tol = tol_f
            score_tol_ok = True
    if not score_tol_ok:
        failure_reasons.append("invalid_score_tol")

    if not callable(scorer_fn):
        failure_reasons.append("invalid_scorer_fn")

    # 1. Validate top-level containers without raising TypeError/KeyError/AttributeError (M6R-P1-01)
    if _is_valid_sequence_container(arms):
        safe_arms: Sequence[Any] = arms
    else:
        failure_reasons.append("invalid_arms_container")
        safe_arms = ()

    if isinstance(rubrics_by_order, Mapping):
        safe_rubrics: Mapping[Any, Any] = rubrics_by_order
    else:
        failure_reasons.append("invalid_rubrics_by_order_container")
        safe_rubrics = {}

    if _is_valid_sequence_container(ans_rows):
        safe_ans_rows: Sequence[Any] = ans_rows
    else:
        failure_reasons.append("invalid_ans_rows_container")
        safe_ans_rows = ()

    if _is_valid_sequence_container(jdg_rows):
        safe_jdg_rows: Sequence[Any] = jdg_rows
    else:
        failure_reasons.append("invalid_jdg_rows_container")
        safe_jdg_rows = ()

    if _is_valid_sequence_container(per_item):
        safe_per_item: Sequence[Any] = per_item
    else:
        failure_reasons.append("invalid_per_item_container")
        safe_per_item = ()

    # Mandatory non-empty arms & expected order set validation
    clean_arms: List[str] = []
    seen_arms: Set[str] = set()
    for a in safe_arms:
        if not isinstance(a, str) or not a.strip():
            failure_reasons.append("invalid_arm_name")
            continue
        if a in seen_arms:
            failure_reasons.append(f"duplicate_arm:{a}")
            continue
        seen_arms.add(a)
        clean_arms.append(a)
    if not clean_arms:
        failure_reasons.append("empty_arms")

    # Validate rubrics_by_order keys (strict order int) and values (non-empty list of non-empty str)
    validated_rubrics: Dict[int, List[str]] = {}
    for rk, rv in safe_rubrics.items():
        rk_int = _parse_strict_order_int(rk)
        if rk_int is None:
            failure_reasons.append("invalid_order_num")
            continue
        if (
            not isinstance(rv, list)
            or len(rv) == 0
            or not all(isinstance(item, str) and bool(item.strip()) for item in rv)
        ):
            failure_reasons.append(f"invalid_rubric_entries:order={rk_int}")
            continue
        validated_rubrics[rk_int] = list(rv)

    if expected_orders is None:
        raw_expected_orders: Sequence[Any] = list(safe_rubrics.keys())
    elif _is_valid_sequence_container(expected_orders):
        raw_expected_orders = list(expected_orders)
    else:
        failure_reasons.append("invalid_expected_orders_container")
        raw_expected_orders = ()

    expected_order_set: Set[int] = set()
    duplicate_expected_orders = 0
    for o_raw in raw_expected_orders:
        o_val = _parse_strict_order_int(o_raw)
        if o_val is None:
            failure_reasons.append("invalid_order_num")
            continue
        if o_val in expected_order_set:
            duplicate_expected_orders += 1
        expected_order_set.add(o_val)
    if duplicate_expected_orders > 0:
        failure_reasons.append("duplicate_expected_orders")
    if not expected_order_set:
        failure_reasons.append("empty_expected_orders")

    if not safe_ans_rows:
        failure_reasons.append("empty_ans_rows")
    if not safe_jdg_rows:
        failure_reasons.append("empty_jdg_rows")
    if not safe_per_item:
        failure_reasons.append("empty_per_item")

    # 2. Index answer receipts safely (no raw KeyError/TypeError on missing/malformed fields)
    ans_by_ow: Dict[Tuple[int, str], Mapping[str, Any]] = {}
    ans_by_cid: Dict[str, Mapping[str, Any]] = {}
    duplicate_answer_ow = 0
    duplicate_answer_cid = 0
    malformed_answer_receipts = 0
    invalid_answer_receipts = 0
    rounds_seen: Counter[str] = Counter()

    for r in safe_ans_rows:
        if not isinstance(r, Mapping):
            malformed_answer_receipts += 1
            failure_reasons.append("malformed_answer_row_not_mapping")
            continue
        raw_rnd = r.get("round")
        if _is_valid_nonempty_str(raw_rnd):
            rounds_seen[raw_rnd] += 1
        raw_o = r.get("order_num")
        raw_wsha = r.get("wire_sha")
        raw_cid = r.get("call_id")
        o = _parse_strict_order_int(raw_o)
        if o is None:
            malformed_answer_receipts += 1
            failure_reasons.append("invalid_order_num")
            continue
        if not _is_valid_wire_sha(raw_wsha):
            malformed_answer_receipts += 1
            failure_reasons.append("invalid_answer_wire_sha")
            continue
        if not _is_valid_nonempty_str(raw_cid) or not _is_valid_nonempty_str(raw_rnd):
            malformed_answer_receipts += 1
            failure_reasons.append("malformed_answer_missing_required_fields")
            continue
        cid_ok, cid_reason = _validate_answer_call_id(
            raw_cid,
            order_num=o,
            round_id=raw_rnd,
            wire_sha=raw_wsha,
        )
        if not cid_ok:
            malformed_answer_receipts += 1
            failure_reasons.append(cid_reason)
            continue
        wsha = raw_wsha
        cid = raw_cid
        if (o, wsha) in ans_by_ow:
            duplicate_answer_ow += 1
        if cid in ans_by_cid:
            duplicate_answer_cid += 1
        ans_by_ow[(o, wsha)] = r
        ans_by_cid[cid] = r

    # 3. Attribute judge receipts to parent (order_num, wire_sha) safely
    jdg_by_ow: Dict[Tuple[int, str], Dict[str, Dict[str, Any]]] = defaultdict(dict)
    unattributed_judge_receipts = 0
    malformed_judge_call_ids = 0
    duplicate_judge_units = 0
    invalid_judge_receipts = 0
    judge_rounds_seen: Counter[str] = Counter()

    for jr in safe_jdg_rows:
        if not isinstance(jr, Mapping):
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("malformed_judge_row_not_mapping")
            continue
        raw_rnd = jr.get("round")
        if _is_valid_nonempty_str(raw_rnd):
            judge_rounds_seen[raw_rnd] += 1
        raw_cid = jr.get("call_id")
        raw_unit = jr.get("unit")
        raw_order = jr.get("order_num")
        raw_jdg_wsha = jr.get("wire_sha")
        parsed_raw_order = _parse_strict_order_int(raw_order)
        if parsed_raw_order is None:
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("invalid_order_num")
            continue
        if not _is_valid_wire_sha(raw_jdg_wsha):
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("invalid_judge_wire_sha")
            continue
        if (
            not _is_valid_nonempty_str(raw_cid)
            or not _is_valid_nonempty_str(raw_rnd)
            or not _is_valid_nonempty_str(raw_unit)
            or "text" not in jr
            or "status" not in jr
            or "ok" not in jr
            or "finish" not in jr
        ):
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("malformed_judge_missing_required_fields")
            continue

        cid = raw_cid
        m = _JUDGE_CID_RE.match(cid)
        if not m:
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            continue
        cid_rnd, cid_order_s, cid_ans_wsha, cid_unit = m.groups()
        if not (1 <= len(cid_order_s) <= 12):
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("malformed_judge_call_id_order_length")
            continue
        try:
            o = _parse_strict_order_int(int(cid_order_s))
        except ValueError:
            o = None
        if o is None:
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            failure_reasons.append("malformed_judge_call_id_order_parse")
            continue
        unit = raw_unit
        if o != parsed_raw_order or unit != cid_unit or cid_rnd != raw_rnd:
            malformed_judge_call_ids += 1
            unattributed_judge_receipts += 1
            continue
        if (o, cid_ans_wsha) not in ans_by_ow:
            unattributed_judge_receipts += 1
            continue
        if unit in jdg_by_ow[(o, cid_ans_wsha)]:
            duplicate_judge_units += 1
        raw_ok = jr.get("ok")
        jdg_by_ow[(o, cid_ans_wsha)][unit] = {
            "status": jr.get("status"),
            "ok": _is_strict_ok(raw_ok),
            "raw_ok": raw_ok,
            "finish": jr.get("finish"),
            "wire_sha": raw_jdg_wsha,
            "text": jr.get("text"),
        }

    all_rounds = set(rounds_seen.keys()) | set(judge_rounds_seen.keys())
    mixed_round_violations = max(0, len(all_rounds) - 1)

    # 4. Pre-validate answer & raw judge receipt contracts + bidirectional unit coverage BEFORE scorer_fn (M6R-P0-01/02)
    recomputed_by_ow: Dict[Tuple[int, str], Dict[str, Any]] = {}
    incomplete_judge_tasks = 0
    extra_judge_units = 0
    invalid_recomputed_scores = 0
    total_judge_units_consumed = 0

    for (o, wsha), ans_rec in sorted(ans_by_ow.items()):
        ans_ok, ans_reason = _validate_answer_receipt_contract(ans_rec)
        if not ans_ok:
            invalid_answer_receipts += 1
            incomplete_judge_tasks += 1
            failure_reasons.append(f"{ans_reason}:order={o}")
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        ans_text = ans_rec["text"]
        rubric = validated_rubrics.get(o)
        if rubric is None:
            incomplete_judge_tasks += 1
            failure_reasons.append(f"invalid_or_empty_rubric:order={o}")
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue
        task_receipts = jdg_by_ow.get((o, wsha), {})

        # Independent bidirectional judge unit coverage check (cannot be bypassed by external scorer_fn)
        expected_unit_set: Set[str] = {f"r{idx}" for idx in range(len(rubric))}
        actual_unit_set: Set[str] = set(task_receipts.keys())
        missing_units = sorted(expected_unit_set - actual_unit_set)
        extra_u_pre = sorted(actual_unit_set - expected_unit_set)
        if extra_u_pre:
            extra_judge_units += len(extra_u_pre)
        if missing_units:
            failure_reasons.append(f"missing_judge_units:order={o}:{','.join(missing_units)}")

        # Independent full raw judge receipt contract validation BEFORE calling scorer_fn
        raw_judge_invalid = False
        for u_name, jrec in sorted(task_receipts.items()):
            j_ok, _, j_reason = _validate_judge_receipt_contract(jrec)
            if not j_ok:
                raw_judge_invalid = True
                invalid_judge_receipts += 1
                failure_reasons.append(f"{j_reason}:order={o}:{u_name}")

        if missing_units or extra_u_pre or raw_judge_invalid:
            incomplete_judge_tasks += 1
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        if not callable(scorer_fn):
            incomplete_judge_tasks += 1
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        try:
            final = scorer_fn({"order": o, "rubric": rubric, "answer": ans_text}, task_receipts)
        except Exception as exc:
            incomplete_judge_tasks += 1
            failure_reasons.append(f"scorer_exception:order={o}:{type(exc).__name__}")
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        if not isinstance(final, Mapping):
            incomplete_judge_tasks += 1
            failure_reasons.append(f"invalid_scorer_return:order={o}")
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        done = final.get("done") is True
        raw_score = final.get("score")
        parsed_score = _parse_strict_unit_score(raw_score, min_val=0.0, max_val=1.0)
        extra_u_post = list(final.get("extra_units") or ()) if _is_valid_sequence_container(final.get("extra_units") or ()) else ["invalid_extra_units"]
        if extra_u_post:
            extra_judge_units += len(extra_u_post)

        if done and parsed_score is None:
            invalid_recomputed_scores += 1

        consumed_ok = True
        if "consumed_units" not in final:
            consumed_ok = False
            failure_reasons.append(f"missing_consumed_units:order={o}")
        else:
            raw_consumed = final.get("consumed_units")
            if not isinstance(raw_consumed, list):
                consumed_ok = False
                failure_reasons.append(f"invalid_consumed_units_type:order={o}")
            elif not all(isinstance(u, str) for u in raw_consumed):
                consumed_ok = False
                failure_reasons.append(f"non_string_consumed_units:order={o}")
            else:
                consumed_set = set(raw_consumed)
                if len(raw_consumed) != len(consumed_set):
                    consumed_ok = False
                    failure_reasons.append(f"duplicate_consumed_units:order={o}")
                elif consumed_set != expected_unit_set:
                    consumed_ok = False
                    failure_reasons.append(f"incomplete_consumed_units:order={o}")

        task_ok = (
            done
            and parsed_score is not None
            and not final.get("blocked")
            and not final.get("next")
            and not extra_u_post
            and consumed_ok
        )
        if not task_ok:
            incomplete_judge_tasks += 1
            recomputed_by_ow[(o, wsha)] = {"done": False, "score": None}
            continue

        total_judge_units_consumed += len(expected_unit_set)
        recomputed_by_ow[(o, wsha)] = {
            "done": True,
            "score": parsed_score,
        }

    # 5. Cross-check per_item + 4-way bidirectional coverage safely
    checked_arm_items = 0
    arm_item_score_mismatches = 0
    arm_item_metadata_mismatches = 0
    invalid_stored_scores = 0
    duplicate_per_item_orders = 0

    per_item_orders: Set[int] = set()
    per_item_ow_keys: Set[Tuple[int, str]] = set()
    per_item_cids: Set[str] = set()
    duplicate_per_item_cids = 0

    for row in safe_per_item:
        if not isinstance(row, Mapping):
            arm_item_metadata_mismatches += 1
            failure_reasons.append("malformed_per_item_row_not_mapping")
            continue
        raw_o = row.get("order")
        o = _parse_strict_order_int(raw_o)
        if o is None:
            arm_item_metadata_mismatches += 1
            failure_reasons.append("invalid_order_num")
            continue
        if o in per_item_orders:
            duplicate_per_item_orders += 1
        per_item_orders.add(o)

        for a in clean_arms:
            checked_arm_items += 1
            wsha_raw = row.get(f"{a}_wire_sha")
            cid_raw = row.get(f"{a}_answer_call_id")
            finish_raw = row.get(f"{a}_finish")
            score_raw = row.get(f"{a}_score")

            if (
                not _is_valid_wire_sha(wsha_raw)
                or not _is_valid_nonempty_str(cid_raw)
                or len(cid_raw) > MAX_ID_STR_LEN
                or bool(_LONG_DIGIT_RUN_RE.search(cid_raw))
                or not _is_valid_nonempty_str(finish_raw)
            ):
                arm_item_metadata_mismatches += 1
                arm_item_score_mismatches += 1
                continue

            wsha = wsha_raw
            cid = cid_raw
            stored_finish = finish_raw
            per_item_ow_keys.add((o, wsha))
            if cid in per_item_cids:
                duplicate_per_item_cids += 1
            per_item_cids.add(cid)

            stored_score = _parse_strict_unit_score(score_raw, min_val=0.0, max_val=1.0)
            if stored_score is None:
                invalid_stored_scores += 1
                arm_item_score_mismatches += 1

            ans_rec = ans_by_cid.get(cid)
            recomp = recomputed_by_ow.get((o, wsha))
            if ans_rec is None or recomp is None:
                arm_item_metadata_mismatches += 1
                arm_item_score_mismatches += 1
                continue
            if (
                ans_rec.get("order_num") != o
                or ans_rec.get("wire_sha") != wsha
                or ans_rec.get("finish") != stored_finish
            ):
                arm_item_metadata_mismatches += 1
            recomp_score = recomp["score"]
            if recomp_score is None or stored_score is None:
                arm_item_score_mismatches += 1
            elif abs(recomp_score - stored_score) > safe_score_tol:
                arm_item_score_mismatches += 1

    # 4-way bidirectional coverage checks
    actual_answer_orders = {o for (o, _) in ans_by_ow.keys()}
    actual_answer_ow_keys = set(ans_by_ow.keys())
    actual_answer_cids = set(ans_by_cid.keys())

    missing_per_item_orders = sorted(expected_order_set - per_item_orders)
    extra_per_item_orders = sorted(per_item_orders - expected_order_set)
    missing_answer_orders = sorted(expected_order_set - actual_answer_orders)
    extra_answer_orders = sorted(actual_answer_orders - expected_order_set)
    missing_answer_ow_keys = sorted(per_item_ow_keys - actual_answer_ow_keys)
    extra_answer_ow_keys = sorted(actual_answer_ow_keys - per_item_ow_keys)
    missing_answer_cids = sorted(per_item_cids - actual_answer_cids)
    extra_answer_cids = sorted(actual_answer_cids - per_item_cids)

    coverage_mismatches = (
        len(missing_per_item_orders)
        + len(extra_per_item_orders)
        + len(missing_answer_orders)
        + len(extra_answer_orders)
        + len(missing_answer_ow_keys)
        + len(extra_answer_ow_keys)
        + len(missing_answer_cids)
        + len(extra_answer_cids)
    )

    if missing_per_item_orders:
        failure_reasons.append(f"missing_per_item_orders:{len(missing_per_item_orders)}")
    if extra_per_item_orders:
        failure_reasons.append(f"extra_per_item_orders:{len(extra_per_item_orders)}")
    if missing_answer_orders:
        failure_reasons.append(f"missing_answer_orders:{len(missing_answer_orders)}")
    if extra_answer_orders:
        failure_reasons.append(f"extra_answer_orders:{len(extra_answer_orders)}")
    if missing_answer_ow_keys:
        failure_reasons.append(f"missing_answer_ow_keys:{len(missing_answer_ow_keys)}")
    if extra_answer_ow_keys:
        failure_reasons.append(f"extra_answer_ow_keys:{len(extra_answer_ow_keys)}")
    if missing_answer_cids:
        failure_reasons.append(f"missing_answer_cids:{len(missing_answer_cids)}")
    if extra_answer_cids:
        failure_reasons.append(f"extra_answer_cids:{len(extra_answer_cids)}")
    if duplicate_per_item_orders > 0:
        failure_reasons.append(f"duplicate_per_item_orders:{duplicate_per_item_orders}")
    if duplicate_per_item_cids > 0:
        failure_reasons.append(f"duplicate_per_item_cids:{duplicate_per_item_cids}")
    if duplicate_answer_cid > 0:
        failure_reasons.append(f"duplicate_answer_cid:{duplicate_answer_cid}")
    if invalid_recomputed_scores > 0:
        failure_reasons.append(f"invalid_recomputed_scores:{invalid_recomputed_scores}")
    if invalid_stored_scores > 0:
        failure_reasons.append(f"invalid_stored_scores:{invalid_stored_scores}")
    if extra_judge_units > 0:
        failure_reasons.append(f"extra_judge_units:{extra_judge_units}")
    if malformed_answer_receipts > 0:
        failure_reasons.append(f"malformed_answer_receipts:{malformed_answer_receipts}")
    if invalid_answer_receipts > 0:
        failure_reasons.append(f"invalid_answer_receipts:{invalid_answer_receipts}")
    if invalid_judge_receipts > 0:
        failure_reasons.append(f"invalid_judge_receipts:{invalid_judge_receipts}")
    if total_judge_units_consumed <= 0:
        failure_reasons.append("zero_judge_units_consumed")

    total_mismatches = (
        arm_item_score_mismatches
        + arm_item_metadata_mismatches
        + unattributed_judge_receipts
        + malformed_judge_call_ids
        + malformed_answer_receipts
        + invalid_answer_receipts
        + invalid_judge_receipts
        + duplicate_judge_units
        + extra_judge_units
        + duplicate_answer_ow
        + duplicate_answer_cid
        + duplicate_per_item_orders
        + duplicate_per_item_cids
        + incomplete_judge_tasks
        + mixed_round_violations
        + invalid_recomputed_scores
        + invalid_stored_scores
        + coverage_mismatches
    )

    audit_passed = (total_mismatches == 0) and (len(failure_reasons) == 0)
    scorer_contract = (
        "default_rubric_mean_scorer"
        if scorer_fn is default_rubric_scorer
        else f"external_scorer:{getattr(scorer_fn, '__name__', 'callable')}"
    )

    return {
        "auditor_version": AUDITOR_VERSION,
        "scorer_contract": scorer_contract,
        "audit_passed": audit_passed,
        "failure_reasons": failure_reasons,
        "judge_recompute_mismatches": total_mismatches,
        "breakdown_mismatches": {
            "arm_item_score_mismatches": arm_item_score_mismatches,
            "arm_item_metadata_mismatches": arm_item_metadata_mismatches,
            "unattributed_judge_receipts": unattributed_judge_receipts,
            "malformed_judge_call_ids": malformed_judge_call_ids,
            "malformed_answer_receipts": malformed_answer_receipts,
            "invalid_answer_receipts": invalid_answer_receipts,
            "invalid_judge_receipts": invalid_judge_receipts,
            "duplicate_judge_units": duplicate_judge_units,
            "extra_judge_units": extra_judge_units,
            "duplicate_answer_ow": duplicate_answer_ow,
            "duplicate_answer_cid": duplicate_answer_cid,
            "duplicate_per_item_orders": duplicate_per_item_orders,
            "duplicate_per_item_cids": duplicate_per_item_cids,
            "incomplete_judge_tasks": incomplete_judge_tasks,
            "mixed_round_violations": mixed_round_violations,
            "invalid_recomputed_scores": invalid_recomputed_scores,
            "invalid_stored_scores": invalid_stored_scores,
            "coverage_mismatches": coverage_mismatches,
        },
        "counts": {
            "expected_orders": len(expected_order_set),
            "expected_arms": len(clean_arms),
            "unique_answer_receipts": len(ans_by_ow),
            "judge_subtask_receipts_total": len(safe_jdg_rows),
            "judge_subtask_receipts_consumed": total_judge_units_consumed,
            "arm_items_checked": checked_arm_items,
            "distinct_rounds": sorted(all_rounds),
        },
    }


def run_tamper_negative_tests(
    *,
    ans_rows: Sequence[Mapping[str, Any]],
    jdg_rows: Sequence[Mapping[str, Any]],
    per_item: Sequence[Mapping[str, Any]],
    rubrics_by_order: Mapping[int, Sequence[str]],
    expected_orders: Optional[Sequence[int]] = None,
    arms: Sequence[str] = ("arm_a", "arm_b"),
    scorer_fn: Callable[[Mapping[str, Any], Mapping[str, Mapping[str, Any]]], Dict[str, Any]] = default_rubric_scorer,
) -> Dict[str, Any]:
    """Verify the auditor catches judge receipt tampering, per-item score tampering, and mixed-round injection."""
    jdg_tampered = [dict(r) for r in deepcopy(jdg_rows)]
    tampered = False
    for idx, jr in enumerate(jdg_tampered):
        txt = str(jr.get("text") or "")
        if '"score": 1' in txt or '"score":1' in txt:
            jdg_tampered[idx]["text"] = re.sub(r'("score"\s*:\s*)1(\.0)?', r"\g<1>0", txt, count=1)
            tampered = True
            break
        if '"score": 0' in txt or '"score":0' in txt:
            jdg_tampered[idx]["text"] = re.sub(r'("score"\s*:\s*)0(\.0)?', r"\g<1>1", txt, count=1)
            tampered = True
            break
    if not tampered:
        raise RuntimeError("No rubric judge receipt available to tamper")

    res_judge_tamper = verify_judge_receipts_in_memory(
        ans_rows=ans_rows,
        jdg_rows=jdg_tampered,
        per_item=per_item,
        rubrics_by_order=rubrics_by_order,
        expected_orders=expected_orders,
        arms=arms,
        scorer_fn=scorer_fn,
    )

    per_item_tampered = [dict(r) for r in deepcopy(per_item)]
    target_arm = arms[0]
    orig_s = float(per_item_tampered[0][f"{target_arm}_score"])
    per_item_tampered[0][f"{target_arm}_score"] = 0.0 if orig_s > 0.5 else 1.0
    res_item_tamper = verify_judge_receipts_in_memory(
        ans_rows=ans_rows,
        jdg_rows=jdg_rows,
        per_item=per_item_tampered,
        rubrics_by_order=rubrics_by_order,
        expected_orders=expected_orders,
        arms=arms,
        scorer_fn=scorer_fn,
    )

    jdg_mixed = [dict(r) for r in deepcopy(jdg_rows)]
    jdg_mixed[0]["round"] = "foreign_stale_round_injected"
    res_mixed = verify_judge_receipts_in_memory(
        ans_rows=ans_rows,
        jdg_rows=jdg_mixed,
        per_item=per_item,
        rubrics_by_order=rubrics_by_order,
        expected_orders=expected_orders,
        arms=arms,
        scorer_fn=scorer_fn,
    )

    return {
        "judge_receipt_tamper_caught": (
            not res_judge_tamper["audit_passed"] and res_judge_tamper["judge_recompute_mismatches"] >= 1
        ),
        "per_item_score_tamper_caught": (
            not res_item_tamper["audit_passed"]
            and res_item_tamper["breakdown_mismatches"]["arm_item_score_mismatches"] >= 1
        ),
        "mixed_round_tamper_caught": (
            not res_mixed["audit_passed"]
            and res_mixed["breakdown_mismatches"]["mixed_round_violations"] >= 1
        ),
    }


def audit_sqlite_receipts(
    *,
    sqlite_path: Path,
    per_item: Sequence[Mapping[str, Any]],
    rubrics_by_order: Mapping[int, Sequence[str]],
    expected_orders: Optional[Sequence[int]] = None,
    arms: Sequence[str] = ("arm_a", "arm_b"),
    scorer_fn: Callable[[Mapping[str, Any], Mapping[str, Mapping[str, Any]]], Dict[str, Any]] = default_rubric_scorer,
    include_tamper_tests: bool = True,
) -> Dict[str, Any]:
    ans_rows, jdg_rows = load_sqlite_receipts_ro(sqlite_path)
    report = verify_judge_receipts_in_memory(
        ans_rows=ans_rows,
        jdg_rows=jdg_rows,
        per_item=per_item,
        rubrics_by_order=rubrics_by_order,
        expected_orders=expected_orders,
        arms=arms,
        scorer_fn=scorer_fn,
    )
    if include_tamper_tests:
        report["tamper_negative_tests"] = run_tamper_negative_tests(
            ans_rows=ans_rows,
            jdg_rows=jdg_rows,
            per_item=per_item,
            rubrics_by_order=rubrics_by_order,
            expected_orders=expected_orders,
            arms=arms,
            scorer_fn=scorer_fn,
        )
    return report
