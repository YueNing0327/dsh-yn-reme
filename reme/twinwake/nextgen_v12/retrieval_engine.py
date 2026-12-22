#!/usr/bin/env python3
"""NextGen V12 Unified Retrieval & Reranking Engine (Dual-Mode Pure CPU).

Fuses:
  - 4-Track Multi-Path Heterogeneous Recall (`@120`, quotas `12/14/14`)
  - 46-dim OOD LambdaRank GBDT Reranker (50 trees, Top-12)
  - Pure-CPU accelerations (7 dead-feature pruning, Top-48 coarse cascade, visible-snapshot
    `TrustedTokCache` reuse, compiled NumPy `FastVectorizedGBDT`) verified within the
    `<= 0.15 pp` offline parity gate (`< 1e-12` vectorized vs pure-Python tree error)
  - Seamless zero-dependency fallback to 100% pure-Python `PureJsonGBDT` when NumPy is absent.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import time
from typing import Any, Sequence

from .joint_reranker import (
    FastVectorizedGBDT,
    PureJsonGBDT,
    argpartition_topk_order,
    build_reranker_candidates,
    extract_joint_pool_features,
    get_zero_split_features,
)
from .multipath_recall import (
    MultiPathConfig,
    MultiPathRecallIndex,
    MultiPathResult,
)

RELEASE_VERSION = "nextgen-v12-retrieval-v1.0"
MODEL_VERSION = "v12-iter4.8-46f-50t"
EXPECTED_NUM_TREES = 50
DEFAULT_WEIGHTS_PATH = Path(__file__).resolve().parent / "weights" / "reranker_tree_v12.json"
DEFAULT_TOP_K = 12
DEFAULT_MAX_POOL = 120
DEFAULT_COARSE_TOP_K = 48


def _validate_engine_top_k(top_k: Any) -> int:
    if type(top_k) is not int:
        raise TypeError(f"[Contract] top_k must be an int, got {type(top_k).__name__}")
    if top_k <= 0:
        raise ValueError(f"[Contract] top_k must be > 0, got {top_k}")
    return top_k


def retrieve_and_rerank_fast(
    mp_index: MultiPathRecallIndex,
    model: FastVectorizedGBDT | PureJsonGBDT,
    query: Any,
    q_vec: Any,
    now_str: Any,
    elig_indices: Sequence[int] | None = None,
    *,
    cfg: MultiPathConfig | None = None,
    top_k: int = DEFAULT_TOP_K,
    coarse_top_k: int = DEFAULT_COARSE_TOP_K,
    tok_cache: Mapping[Any, Any] | None = None,
    return_full_order: bool = False,
) -> dict[str, Any]:
    """End-to-end retrieval + reranking returning candidates, features, scores, Top-K & timing."""
    eff_top_k = _validate_engine_top_k(top_k)
    t0 = time.perf_counter()
    eff_cfg = cfg if cfg is not None else MultiPathConfig.for_pool(DEFAULT_MAX_POOL)
    mp_res: MultiPathResult = mp_index.retrieve(query, q_vec, now_str, elig_indices, cfg=eff_cfg)
    t1 = time.perf_counter()

    cands = build_reranker_candidates(
        mp_res,
        turns=None,
        elig_indices=mp_res.elig_global_indices,
        tok_cache=tok_cache,
        auto_reuse_result_tok_cache=True,
    )
    dead_feats = getattr(model, "zero_split_features", None)
    if dead_feats is None:
        dead_feats = get_zero_split_features(model)
    prefer_np = getattr(model, "backend", "pure_python") == "numpy_vec"
    feats, fixed_scores = extract_joint_pool_features(
        query,
        cands,
        mp_res.visible_idfs,
        len(mp_res.elig_global_indices),
        feature_names=model.features,
        dead_features=dead_feats,
        coarse_top_k=coarse_top_k,
        prefer_numpy=prefer_np,
    )
    t2 = time.perf_counter()

    if isinstance(model, FastVectorizedGBDT):
        scores_raw = model.predict_batch_array(feats)
    else:
        scores_raw = model.predict_batch(feats)

    tids = [int(c["tid"]) for c in cands]
    if return_full_order:
        order = sorted(range(len(cands)), key=lambda i: (-float(scores_raw[i]), tids[i]))
    else:
        order = argpartition_topk_order(scores_raw, tids, eff_top_k)
    t3 = time.perf_counter()

    top_k_indices = order[:eff_top_k]
    return {
        "mp_result": mp_res,
        "candidates": cands,
        "features": feats,
        "scores": scores_raw,
        "order": order,
        "top_k_indices": top_k_indices,
        "top_k_tids": [tids[i] for i in top_k_indices],
        "fixed_scores": fixed_scores,
        "pool_size": mp_res.pool_size,
        "backend": getattr(model, "backend", "pure_python"),
        "model_version": MODEL_VERSION,
        "timing_ms": {
            "recall_ms": (t1 - t0) * 1000.0,
            "feat_ms": (t2 - t1) * 1000.0,
            "tree_ms": (t3 - t2) * 1000.0,
            "e2e_ms": (t3 - t0) * 1000.0,
        },
    }


class NextGenV12RetrievalEngine:
    """Production facade for NextGen V12 Pure Retrieval Drop-In (`@120` -> Top-12)."""

    def __init__(
        self,
        weights_path: str | Path | None = None,
        *,
        max_pool: int = DEFAULT_MAX_POOL,
        top_k: int = DEFAULT_TOP_K,
        coarse_top_k: int = DEFAULT_COARSE_TOP_K,
        force_pure_python: bool = False,
    ) -> None:
        self.default_top_k = _validate_engine_top_k(top_k)
        self.default_cfg = MultiPathConfig.for_pool(int(max_pool))
        self.default_coarse_top_k = int(coarse_top_k)
        self.weights_path = Path(weights_path) if weights_path is not None else DEFAULT_WEIGHTS_PATH
        self.model = FastVectorizedGBDT.load(
            self.weights_path,
            force_pure_python=force_pure_python,
            expected_num_trees=EXPECTED_NUM_TREES,
        )
        self.model_version = MODEL_VERSION

    @property
    def backend(self) -> str:
        """Return active inference backend name (`numpy_vec` or `pure_python`)."""
        return self.model.backend

    @staticmethod
    def build_index(
        turns: Sequence[dict[str, Any]],
        turn_vecs: Any,
        *,
        passage_norm_beta: float = 0.5,
        max_snapshots: int = 8,
    ) -> MultiPathRecallIndex:
        """Construct a hardened `MultiPathRecallIndex` over `turns` and `turn_vecs`."""
        return MultiPathRecallIndex(
            turns,
            turn_vecs,
            passage_norm_beta=passage_norm_beta,
            max_snapshots=max_snapshots,
        )

    def retrieve_and_rerank(
        self,
        mp_index: MultiPathRecallIndex,
        query: Any,
        q_vec: Any,
        now_str: Any,
        elig_indices: Sequence[int] | None = None,
        *,
        cfg: MultiPathConfig | None = None,
        top_k: int | None = None,
        coarse_top_k: int | None = None,
        tok_cache: Mapping[Any, Any] | None = None,
        return_full_order: bool = False,
    ) -> dict[str, Any]:
        """Run end-to-end 4-track recall and 46-dim GBDT reranking."""
        return retrieve_and_rerank_fast(
            mp_index,
            self.model,
            query,
            q_vec,
            now_str,
            elig_indices,
            cfg=cfg if cfg is not None else self.default_cfg,
            top_k=self.default_top_k if top_k is None else _validate_engine_top_k(top_k),
            coarse_top_k=self.default_coarse_top_k if coarse_top_k is None else int(coarse_top_k),
            tok_cache=tok_cache,
            return_full_order=return_full_order,
        )
