"""Pluggable Bilingual Debiased V12 GBDT Reranker Bridge for Steno v3 L2.

Clean separation of concerns:
- Runs V12 MultiPathRecallIndex (using L0 authorized turns & real embeddings) + FastVectorizedGBDT
  loaded with bilingual debiased weights (R3 Universal default, or R2 Universal).
- Outputs ONLY `dict[record_id, score]` for Steno v3 L2 Adjudicator; NEVER bypasses L2
  supersedes-monotonicity, NEVER bypasses correction-exempt AdaGReS, and NEVER touches L3/L4.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from reme.twinwake.nextgen_v12.joint_reranker import (
    FastVectorizedGBDT,
    build_reranker_candidates,
    extract_joint_pool_features,
)
from reme.twinwake.nextgen_v12.multipath_recall import MultiPathConfig, MultiPathRecallIndex
from reme.twinwake.nextgen_v12 import v12_bridge

_WEIGHTS_DIR = Path(__file__).resolve().parent / "weights"
DEFAULT_R3_UNIVERSAL_PATH = Path(
    os.environ.get(
        "STENO_V3_RERANKER_PATH",
        str(_WEIGHTS_DIR / "reranker_tree_v12_r4_strict_negmono_prod.json"),
    )
)
DEFAULT_R2_UNIVERSAL_PATH = _WEIGHTS_DIR / "reranker_tree_v12_bilingual_debiased_universal.json"


@dataclass
class DomainIndexBundle:
    mp_index: MultiPathRecallIndex
    turns: list[dict[str, Any]]
    turn_vecs: np.ndarray


class DebiasedV12Scorer:
    """Stateless domain-index + bilingual debiased GBDT scorer producing L2 `external_rank_scores`."""

    def __init__(self, model_path: str | Path = DEFAULT_R3_UNIVERSAL_PATH) -> None:
        self.model_path = Path(model_path)
        self.model = FastVectorizedGBDT.load(self.model_path)

    @staticmethod
    def build_domain_index(turns: Sequence[Mapping[str, Any]], turn_vecs: np.ndarray) -> DomainIndexBundle:
        v12_turns: list[dict[str, Any]] = []
        for idx, t in enumerate(turns):
            tid = int(t["tid"]) if "tid" in t else (int(t["turn"]) if isinstance(t.get("turn"), int) else idx + 1)
            sess = t.get("session") or t.get("session_id")
            v12_turns.append(
                {
                    "id": tid,
                    "authorized": True,
                    "session": sess,
                    "session_id": sess,
                    "date": str(t.get("timestamp") or "")[:10],
                    "time": str(t.get("timestamp") or ""),
                    "spoken_at": str(t.get("timestamp") or ""),
                    "known_at": str(t.get("known_at") or t.get("timestamp") or ""),
                    "user": str(t.get("user") or ""),
                    "assistant": str(t.get("assistant") or ""),
                }
            )
        arr = np.asarray(turn_vecs, dtype=np.float64)
        return DomainIndexBundle(
            mp_index=MultiPathRecallIndex(v12_turns, arr),
            turns=v12_turns,
            turn_vecs=arr,
        )

    def score_query(
        self,
        *,
        mp_index: DomainIndexBundle | MultiPathRecallIndex,
        query: str,
        q_vec: np.ndarray,
        now_str: str,
        id_prefix: str = "t",
        top_k: int = 12,
        correction_protect: bool = True,
    ) -> dict[str, float]:
        """Return `{record_id: ordered_score}` using full 46-dim R3 features + production AdaGReS correction_protect."""
        if isinstance(mp_index, DomainIndexBundle):
            idx_obj = mp_index.mp_index
            turns = mp_index.turns
            turn_vecs = mp_index.turn_vecs
        else:
            idx_obj = mp_index
            turns = None
            turn_vecs = None

        cfg_120 = MultiPathConfig.for_pool(120)
        q_list = np.asarray(q_vec, dtype=np.float64).tolist()
        mp_res = idx_obj.retrieve(query, q_list, now_str, cfg=cfg_120)
        cands = build_reranker_candidates(mp_res, turns, mp_res.elig_global_indices)
        if not cands:
            return {}

        feats, _ = extract_joint_pool_features(
            query,
            cands,
            mp_res.visible_idfs,
            len(mp_res.elig_global_indices),
            feature_names=self.model.features,
        )
        raw_scores = self.model.predict_batch_array(feats)

        # Apply production AdaGReS (passing correction_protect when supported by v12_bridge)
        order = sorted(range(len(cands)), key=lambda i: (-float(raw_scores[i]), int(cands[i]["tid"])))
        raw_top_tids = [int(cands[i]["tid"]) for i in order[:top_k]]
        deduped_tids = None
        if turn_vecs is not None and len(cands) > 1:
            import inspect
            sig = inspect.signature(v12_bridge._apply_adagres_dedup)
            kwargs: dict[str, Any] = {"top_k": top_k, "alpha": 0.20}
            if "correction_protect" in sig.parameters:
                kwargs["correction_protect"] = correction_protect
            deduped_tids = v12_bridge._apply_adagres_dedup(cands, raw_scores, turn_vecs, **kwargs)
        if not deduped_tids:
            deduped_tids = raw_top_tids

        # Encode exact rank order cleanly so L2 preserves top-K order deterministically without double-dedup distortion
        out: dict[str, float] = {}
        top_set: set[int] = set()
        for rank, tid in enumerate(deduped_tids):
            tid_i = int(tid)
            top_set.add(tid_i)
            out[f"{id_prefix}{tid_i}"] = 100.0 - rank * 0.1
        for i, c in enumerate(cands):
            tid_i = int(c["tid"])
            if tid_i not in top_set:
                out[f"{id_prefix}{tid_i}"] = float(raw_scores[i])
        return out
