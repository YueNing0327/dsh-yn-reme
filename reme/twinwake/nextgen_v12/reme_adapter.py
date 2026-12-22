#!/usr/bin/env python3
"""Drop-in ReMe Integration Adapter for NextGen V12 Retrieval.

Features:
  - Conservative default-OFF environment toggle:
        `REME_TWINWAKE_V12_RETRIEVAL` (default `'0'`; set `'1'` to enable V12 retrieval).
  - Strict full-chain input contract enforcement:
        Invalid `turns` / duplicate `turn_id`, invalid dense document/query vectors
        (`None`/`bool`/`NaN`/`Inf`/`10**400`/shape mismatch), and invalid `now_str`
        ALWAYS raise `ValueError` or `TypeError` directly (never swallowed into fallback).
  - Isolated model/runtime fail-safe fallback with transient-failure self-healing:
        Engine initialization, missing/corrupt weights (`FileNotFoundError`, `OSError`,
        `json.JSONDecodeError`, corrupt schema), and non-contract runtime failures fall back
        with zero crash to deterministic native `RRF@12`. Failed engine loads are never
        permanently latched, so long-lived processes automatically self-heal on subsequent
        calls once weights recover (and `reset_engine()` allows explicit reload).
  - Structured `runtime_trace` telemetry on every call:
        `v12_enabled`, `v12_fallback`, `fallback_reason`, `order_changed`, `pool_size`,
        `latency_ms`, `backend` (`numpy_vec` | `pure_python` | `native_rrf_fallback`),
        `model_version`.
"""

from __future__ import annotations

import array
from collections.abc import Callable, Mapping
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Sequence

from .joint_reranker import ModelWeightError
from .multipath_recall import (
    FieldedBM25FClean,
    MultiPathConfig,
    MultiPathRecallIndex,
    _HAS_NUMPY,
    _VerifiedVisibleSnapshot,
    _py_dot,
    _sanitize_vec_1d,
    _sanitize_vec_2d,
    _validate_turn_vecs_2d,
    _validate_turns_sequence,
    _vec_dim,
    explain_turn_ineligibility,
    parse_ascii_int_id,
    parse_exact_utc_ns,
)
from .retrieval_engine import (
    DEFAULT_COARSE_TOP_K,
    DEFAULT_MAX_POOL,
    DEFAULT_TOP_K,
    DEFAULT_WEIGHTS_PATH,
    MODEL_VERSION,
    NextGenV12RetrievalEngine,
)

if _HAS_NUMPY:
    import numpy as np  # type: ignore[import-not-found]
else:
    np = None  # type: ignore[assignment]

ENV_TOGGLE_NAME = "REME_TWINWAKE_V12_RETRIEVAL"


def is_v12_retrieval_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True iff `REME_TWINWAKE_V12_RETRIEVAL == '1'` (conservative default `'0'`)."""
    src = os.environ if env is None else env
    raw = str(src.get(ENV_TOGGLE_NAME, "0")).strip()
    return raw == "1"


def _validate_now_str(now_str: Any) -> int:
    """Strictly validate exact UTC ISO-8601 `now_str` and return nanosecond timestamp."""
    if not isinstance(now_str, str):
        raise TypeError(f"[Contract] now_str must be a UTC ISO-8601 str, got {type(now_str).__name__}")
    now_ns = parse_exact_utc_ns(now_str)
    if now_ns is None:
        raise ValueError(f"[Contract] Invalid UTC ISO-8601 now_str: {now_str!r}")
    return now_ns


def _validate_top_k(top_k: Any) -> int:
    """Strictly validate exact positive int `top_k` (reject bool, np.bool_, float, str, <= 0)."""
    if type(top_k) is not int:
        raise TypeError(f"[Contract] top_k must be an int, got {type(top_k).__name__}")
    if top_k <= 0:
        raise ValueError(f"[Contract] top_k must be > 0, got {top_k}")
    return top_k


def _validate_q_vec_standalone(q_vec: Any) -> None:
    """Strictly validate a 1D query vector when `turn_vecs` is None."""
    if q_vec is None:
        return
    if _HAS_NUMPY and type(q_vec) is np.ndarray:
        if q_vec.ndim != 1:
            raise ValueError(f"[Contract] Query vector must be 1D, got shape {q_vec.shape}")
        if q_vec.dtype.kind not in ("i", "u", "f"):
            raise ValueError(f"[Contract] Unsupported non-real query vector dtype: {q_vec.dtype}")
        dim = int(q_vec.shape[0])
    elif type(q_vec) in (list, tuple, array.array):
        dim = len(q_vec)
    else:
        raise ValueError(
            "[Contract] Query vector must be a 1D list, tuple, array.array, or 1D np.ndarray, "
            f"got {type(q_vec).__name__}",
        )
    if dim <= 0:
        raise ValueError("[Contract] Query vector dimension must be > 0")
    _sanitize_vec_1d(q_vec, dim)


def _validate_turns_and_vecs(
    turns: Any,
    turn_vecs: Any,
    q_vec: Any,
    *,
    label: str = "turns",
    expected_dim: int | None = None,
) -> None:
    """Validate a `(turns, turn_vecs, q_vec)` triple: container/record types, valid unique turn_id, finite vectors."""
    turns_list = _validate_turns_sequence(turns, label=label)

    n_docs = len(turns_list)
    if turn_vecs is not None:
        _, inferred_dim = _validate_turn_vecs_2d(turn_vecs, n_docs)
        eff_dim = inferred_dim if inferred_dim is not None else expected_dim
        if q_vec is not None:
            if eff_dim is not None:
                _sanitize_vec_1d(q_vec, eff_dim)
            else:
                _validate_q_vec_standalone(q_vec)
    elif q_vec is not None:
        if expected_dim is not None:
            _sanitize_vec_1d(q_vec, expected_dim)
        else:
            _validate_q_vec_standalone(q_vec)


def _validate_input_contract(
    turns: Sequence[Mapping[str, Any]] | None,
    turn_vecs: Any,
    q_vec: Any,
    now_str: Any,
    *,
    mp_index: MultiPathRecallIndex | None = None,
    top_k: Any = DEFAULT_TOP_K,
) -> int:
    """Enforce strict full-chain input contract before toggle, mp_index, or weight loading.

    Always raises `ValueError` or `TypeError` on contract violations regardless of toggle state,
    prebuilt `mp_index`, or missing/corrupt weights:
      - Invalid `now_str` (non-str or malformed UTC timestamp)
      - Invalid `top_k` type (bool or non-int)
      - Invalid `turns` container/record types or duplicate `turn_id`
      - Invalid `turn_vecs` or `q_vec` (`None`/`bool`/0D `np.ndarray`/`complex`/`str`/`NaN`/`Inf`/`10**400`/
        shape mismatch)
      - When `mp_index` is supplied, validates BOTH `mp_index`'s live backing data (duplicate
        `turn_id`, document vectors even when `q_vec is None`, and `q_vec` dimension compatibility)
        AND any caller-supplied `turns`/`turn_vecs` arguments.
    """
    _validate_top_k(top_k)

    now_ns = _validate_now_str(now_str)

    if mp_index is not None:
        if not isinstance(mp_index, MultiPathRecallIndex):
            raise TypeError(f"[Contract] mp_index must be MultiPathRecallIndex, got {type(mp_index).__name__}")
        raw_turns = getattr(mp_index, "_raw_turns", None)
        raw_vecs = getattr(mp_index, "_raw_turn_vecs", None)
        mp_dim = getattr(mp_index, "_dense_dim", None)
        # Fast path for authentic immutable _VerifiedVisibleSnapshot when no extra
        # caller turns/turn_vecs are supplied: backing turns and read-only float64
        # matrix were already strictly validated and frozen at snapshot creation.
        is_sealed_snapshot = (
            type(mp_index) is _VerifiedVisibleSnapshot
            and turns is None
            and turn_vecs is None
            and type(raw_turns) is tuple
            and len(raw_turns) == mp_index.n_docs
            and (
                (not getattr(mp_index, "_has_dense_vecs", True) and raw_vecs is None)
                or (
                    raw_vecs is getattr(mp_index, "turn_vecs", None)
                    and (
                        (
                            _HAS_NUMPY
                            and type(raw_vecs) is np.ndarray
                            and not raw_vecs.flags.writeable
                            and raw_vecs.dtype == np.float64
                            and raw_vecs.ndim == 2
                            and raw_vecs.shape[0] == mp_index.n_docs
                            and (mp_dim is None or raw_vecs.shape[1] == mp_dim)
                        )
                        or (not _HAS_NUMPY and type(raw_vecs) is tuple and len(raw_vecs) == mp_index.n_docs)
                    )
                )
            )
        )
        if is_sealed_snapshot:
            if q_vec is not None:
                if mp_dim is not None:
                    _sanitize_vec_1d(q_vec, mp_dim)
                else:
                    _validate_q_vec_standalone(q_vec)
            return now_ns
        _validate_turns_and_vecs(raw_turns, raw_vecs, q_vec, label="mp_index._raw_turns", expected_dim=mp_dim)
        # Also validate any caller-supplied turns / turn_vecs so prebuilt mp_index never silently bypasses bad args
        if turns is not None:
            _validate_turns_and_vecs(turns, turn_vecs, q_vec, label="turns")
        elif turn_vecs is not None:
            _, tv_dim = _validate_turn_vecs_2d(turn_vecs, mp_index.n_docs)
            eff_dim = tv_dim if tv_dim is not None else mp_dim
            if q_vec is not None:
                if eff_dim is not None:
                    _sanitize_vec_1d(q_vec, eff_dim)
                else:
                    _validate_q_vec_standalone(q_vec)
        return now_ns

    _validate_turns_and_vecs(turns, turn_vecs, q_vec, label="turns")
    return now_ns


def native_rrf_fallback(
    turns: Sequence[Mapping[str, Any]],
    turn_vecs: Any,
    query: Any,
    q_vec: Any,
    now_str: Any,
    elig_indices: Sequence[int] | None = None,
    *,
    top_k: int = DEFAULT_TOP_K,
    rrf_k: float = 60.0,
) -> tuple[list[int], int]:
    """Audit-safe deterministic native `RRF@K` (Dense + BM25F, k=60) fallback.

    Strictly enforces the same input contract as the core V12 engine:
      - Rejects invalid `now_str`, invalid `turns`, duplicate `turn_id`, and malformed
        dense document/query vectors with `ValueError` / `TypeError`.
      - Enforces exact nanosecond UTC eligibility (`authorized is True`, `known_at <= now`).
    Returns `(top_k_turn_ids, eligible_pool_size)`.
    """
    now_ns = _validate_input_contract(turns, turn_vecs, q_vec, now_str, top_k=top_k)
    if top_k <= 0 or not turns:
        return [], 0

    n_all = len(turns)
    cand_idxs = range(n_all) if elig_indices is None else elig_indices
    vis_idxs: list[int] = []
    vis_turns: list[Mapping[str, Any]] = []
    vis_tids: list[int] = []
    seen_i: set[int] = set()
    seen_tid: set[int] = set()
    for raw_i in cand_idxs:
        if isinstance(raw_i, bool) or not isinstance(raw_i, int):
            continue
        if 0 <= raw_i < n_all and raw_i not in seen_i:
            t = turns[raw_i]
            if explain_turn_ineligibility(t, now_ns) is not None:
                continue
            tid = parse_ascii_int_id(t["id"])
            if tid in seen_tid:
                raise ValueError(f"[Contract] Duplicate turn_id detected in visible turns: {tid}")
            seen_i.add(raw_i)
            seen_tid.add(tid)
            vis_idxs.append(raw_i)
            vis_turns.append(t)
            vis_tids.append(tid)

    n_vis = len(vis_turns)
    if n_vis == 0:
        return [], 0

    # Lexical BM25F scores
    bm25f = FieldedBM25FClean(vis_turns)
    lex_raw = bm25f.score_all(query)
    lex_scores = lex_raw.tolist() if (_HAS_NUMPY and isinstance(lex_raw, np.ndarray)) else list(lex_raw)

    # Dense scores (strictly validated; never silently swallows malformed vectors)
    dense_scores = [0.0] * n_vis
    if turn_vecs is not None and q_vec is not None:
        sliced = getattr(MultiPathRecallIndex, "_slice_visible_vecs")(turn_vecs, vis_idxs)
        clean_2d = _sanitize_vec_2d(sliced, n_vis)
        clean_1d = _sanitize_vec_1d(q_vec, _vec_dim(clean_2d))
        if _HAS_NUMPY and isinstance(clean_2d, np.ndarray):
            d_raw = np.nan_to_num((clean_2d @ clean_1d).astype(np.float64), nan=0.0, posinf=0.0, neginf=0.0)
            dense_scores = d_raw.tolist()
        else:
            dense_scores = [v if math.isfinite(v) else 0.0 for v in (_py_dot(tv, clean_1d) for tv in clean_2d)]

    dense_order = sorted(range(n_vis), key=lambda i: (-dense_scores[i], vis_tids[i]))
    lex_order = sorted(range(n_vis), key=lambda i: (-lex_scores[i], vis_tids[i]))

    dense_rk = [0] * n_vis
    for rk, i in enumerate(dense_order, 1):
        dense_rk[i] = rk
    lex_rk = [n_vis + 1] * n_vis
    rk_pos = 1
    for i in lex_order:
        if lex_scores[i] > 0.0:
            lex_rk[i] = rk_pos
            rk_pos += 1

    rrf_scores = [(1.0 / (rrf_k + dense_rk[i])) + (1.0 / (rrf_k + lex_rk[i])) for i in range(n_vis)]
    final_order = sorted(range(n_vis), key=lambda i: (-rrf_scores[i], vis_tids[i]))
    return [vis_tids[i] for i in final_order[:top_k]], n_vis


class ReMeTwinWakeV12Adapter:
    """Zero-crash drop-in retrieval adapter for ReMe with env toggle & structured runtime_trace."""

    def __init__(
        self,
        weights_path: str | Path | None = None,
        *,
        max_pool: int = DEFAULT_MAX_POOL,
        top_k: int = DEFAULT_TOP_K,
        coarse_top_k: int = DEFAULT_COARSE_TOP_K,
        force_pure_python: bool = False,
    ) -> None:
        self.weights_path = Path(weights_path) if weights_path is not None else DEFAULT_WEIGHTS_PATH
        self.max_pool = int(max_pool)
        self.top_k = _validate_top_k(top_k)
        self.coarse_top_k = int(coarse_top_k)
        self.force_pure_python = bool(force_pure_python)
        self._engine: NextGenV12RetrievalEngine | None = None

    def reset_engine(self) -> None:
        """Clear the cached retrieval engine so the next call reloads weights fresh."""
        self._engine = None

    def _get_engine(self) -> NextGenV12RetrievalEngine:
        if self._engine is not None:
            return self._engine
        self._engine = NextGenV12RetrievalEngine(
            weights_path=self.weights_path,
            max_pool=self.max_pool,
            top_k=self.top_k,
            coarse_top_k=self.coarse_top_k,
            force_pure_python=self.force_pure_python,
        )
        return self._engine

    def retrieve(
        self,
        turns: Sequence[Mapping[str, Any]] | None,
        turn_vecs: Any,
        query: Any,
        q_vec: Any,
        now_str: Any,
        elig_indices: Sequence[int] | None = None,
        *,
        mp_index: MultiPathRecallIndex | None = None,
        top_k: int | None = None,
        enabled: bool | None = None,
        env: Mapping[str, str] | None = None,
        fallback_fn: Callable[[], Sequence[int]] | None = None,
        compute_baseline_diff: bool = True,
    ) -> dict[str, Any]:
        """Execute V12 retrieval when enabled, enforcing strict input contracts.

        Contract violations (duplicate `turn_id`, invalid vectors, invalid `now_str`/`turns`)
        always raise `ValueError` or `TypeError` directly. Model loading or non-contract
        runtime failures fall back with zero crash to deterministic native `RRF@12`.
        """
        t0 = time.perf_counter()
        raw_top_k = self.top_k if top_k is None else top_k
        _validate_input_contract(
            turns,
            turn_vecs,
            q_vec,
            now_str,
            mp_index=mp_index,
            top_k=raw_top_k,
        )
        eff_top_k = int(raw_top_k)
        v12_requested = is_v12_retrieval_enabled(env) if enabled is None else bool(enabled)

        def _run_fallback(reason: str) -> dict[str, Any]:
            if self.max_pool <= 0:
                fb_tids, fb_pool = [], 0
            elif fallback_fn is not None:
                fb_tids = [int(x) for x in fallback_fn()][: max(0, eff_top_k)]
                fb_pool = len(fb_tids)
            else:
                fb_turns = getattr(mp_index, "_raw_turns") if mp_index is not None else turns
                fb_vecs = getattr(mp_index, "_raw_turn_vecs") if mp_index is not None else turn_vecs
                fb_tids, fb_pool = native_rrf_fallback(
                    fb_turns,
                    fb_vecs,
                    query,
                    q_vec,
                    now_str,
                    elig_indices,
                    top_k=eff_top_k,
                )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "top_k_tids": fb_tids,
                "runtime_trace": {
                    "v12_enabled": v12_requested,
                    "v12_fallback": True,
                    "fallback_reason": reason,
                    "order_changed": False,
                    "pool_size": fb_pool,
                    "latency_ms": round(elapsed_ms, 4),
                    "backend": "native_rrf_fallback",
                    "model_version": MODEL_VERSION,
                },
            }

        if not v12_requested:
            return _run_fallback("disabled_by_env")

        # Phase 1: Model / weights loading (missing or corrupt weights -> safe RRF fallback)
        try:
            engine = self._get_engine()
        except (ModelWeightError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
            return _run_fallback(f"model_load_error:{type(exc).__name__}: {exc}")
        except Exception as exc:
            return _run_fallback(f"model_load_error:{type(exc).__name__}: {exc}")

        # Phase 2: Index & V12 execution (contract errors propagate; model/runtime errors fall back)
        try:
            idx = mp_index if mp_index is not None else engine.build_index(turns, turn_vecs)
            res = engine.retrieve_and_rerank(
                idx,
                query,
                q_vec,
                now_str,
                elig_indices,
                cfg=MultiPathConfig.for_pool(self.max_pool),
                top_k=eff_top_k,
                coarse_top_k=self.coarse_top_k,
            )
            v12_tids = list(res["top_k_tids"])
            if not compute_baseline_diff:
                order_changed = False
            elif self.max_pool <= 0:
                order_changed = v12_tids != []
            else:
                fb_turns = getattr(mp_index, "_raw_turns") if mp_index is not None else turns
                fb_vecs = getattr(mp_index, "_raw_turn_vecs") if mp_index is not None else turn_vecs
                baseline_tids, _ = native_rrf_fallback(
                    fb_turns,
                    fb_vecs,
                    query,
                    q_vec,
                    now_str,
                    elig_indices,
                    top_k=eff_top_k,
                )
                order_changed = v12_tids != baseline_tids
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "top_k_tids": res["top_k_tids"],
                "candidates": res["candidates"],
                "scores": res["scores"],
                "timing_ms": res["timing_ms"],
                "runtime_trace": {
                    "v12_enabled": True,
                    "v12_fallback": False,
                    "fallback_reason": None,
                    "order_changed": order_changed,
                    "pool_size": int(res["pool_size"]),
                    "latency_ms": round(elapsed_ms, 4),
                    "backend": str(res["backend"]),
                    "model_version": str(res["model_version"]),
                },
            }
        except ModelWeightError as exc:
            return _run_fallback(f"model_load_error:{type(exc).__name__}: {exc}")
        except (ValueError, TypeError):
            raise
        except Exception as exc:
            return _run_fallback(f"runtime_error:{type(exc).__name__}: {exc}")
