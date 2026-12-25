"""Pluggable Bilingual Debiased V12 GBDT Reranker Bridge for Steno v3 L2.

Clean separation of concerns:
- Runs V12 MultiPathRecallIndex (using L0 authorized turns & real embeddings) + FastVectorizedGBDT
  loaded with bilingual debiased weights (R3 Universal default, or R2 Universal).
- Outputs ONLY `dict[record_id, score]` for Steno v3 L2 Adjudicator; NEVER bypasses L2
  supersedes-monotonicity, NEVER bypasses correction-exempt AdaGReS, and NEVER touches L3/L4.
"""
from __future__ import annotations

import inspect
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import threading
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
DEFAULT_R4_PROD_PATH = _WEIGHTS_DIR / "reranker_tree_v12_r4_strict_negmono_prod.json"
DEFAULT_R3_UNIVERSAL_PATH = Path(
    os.environ.get(
        "STENO_V3_RERANKER_PATH",
        str(DEFAULT_R4_PROD_PATH),
    )
)
DEFAULT_R2_UNIVERSAL_PATH = _WEIGHTS_DIR / "reranker_tree_v12_bilingual_debiased_universal.json"

_SCORER_CACHE_LOCK = threading.Lock()
_SCORER_CACHE: dict[Path, "DebiasedV12Scorer"] = {}


def get_default_r4_scorer(model_path: str | Path | None = None) -> "DebiasedV12Scorer":
    """Return a process-wide cached `DebiasedV12Scorer` for the bundled R4 GBDT weights."""
    if model_path is None:
        env_override = os.environ.get("STENO_V3_RERANKER_PATH", "").strip()
        resolved = Path(env_override) if env_override else DEFAULT_R4_PROD_PATH
    else:
        resolved = Path(model_path)
    resolved = resolved.resolve()
    with _SCORER_CACHE_LOCK:
        scorer = _SCORER_CACHE.get(resolved)
        if scorer is None:
            scorer = DebiasedV12Scorer(resolved)
            _SCORER_CACHE[resolved] = scorer
        return scorer


@dataclass
class DomainIndexBundle:
    mp_index: MultiPathRecallIndex
    turns: list[dict[str, Any]]
    turn_vecs: np.ndarray | None


class DebiasedV12Scorer:
    """Stateless domain-index + bilingual debiased GBDT scorer producing L2 `external_rank_scores`."""

    def __init__(self, model_path: str | Path = DEFAULT_R3_UNIVERSAL_PATH) -> None:
        self.model_path = Path(model_path)
        self.model = FastVectorizedGBDT.load(self.model_path)

    @property
    def model_version(self) -> str:
        return str(getattr(self.model, "version", "") or self.model_path.stem)

    @staticmethod
    def _apply_dedup(
        cands: Sequence[Mapping[str, Any]],
        raw_scores: Any,
        turn_vecs: Any,
        *,
        top_k: int,
        correction_protect: bool,
    ) -> list[int]:
        order = sorted(range(len(cands)), key=lambda i: (-float(raw_scores[i]), int(cands[i]["tid"])))
        raw_top_tids = [int(cands[i]["tid"]) for i in order[:top_k]]
        deduped_tids = None
        if turn_vecs is not None and len(cands) > 1:
            sig = inspect.signature(v12_bridge._apply_adagres_dedup)
            kwargs: dict[str, Any] = {"top_k": top_k, "alpha": 0.20}
            if "correction_protect" in sig.parameters:
                kwargs["correction_protect"] = correction_protect
            deduped_tids = v12_bridge._apply_adagres_dedup(cands, raw_scores, turn_vecs, **kwargs)
        return deduped_tids or raw_top_tids

    @staticmethod
    def build_domain_index(
        turns: Sequence[Mapping[str, Any]],
        turn_vecs: np.ndarray | None,
    ) -> DomainIndexBundle:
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
        arr = np.asarray(turn_vecs, dtype=np.float64) if turn_vecs is not None else None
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
        q_vec: np.ndarray | None,
        now_str: str,
        id_prefix: str = "t",
        top_k: int = 12,
        correction_protect: bool = True,
    ) -> dict[str, float]:
        """Return `{record_id: ordered_score}` using full 46-dim R4 features + production AdaGReS correction_protect."""
        if isinstance(mp_index, DomainIndexBundle):
            idx_obj = mp_index.mp_index
            turns = mp_index.turns
            turn_vecs = mp_index.turn_vecs
        else:
            idx_obj = mp_index
            turns = None
            turn_vecs = None

        cfg_120 = MultiPathConfig.for_pool(120)
        q_list = np.asarray(q_vec, dtype=np.float64).tolist() if q_vec is not None else None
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
        deduped_tids = self._apply_dedup(
            cands,
            raw_scores,
            turn_vecs,
            top_k=top_k,
            correction_protect=correction_protect,
        )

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

    def score_evidence_map(
        self,
        *,
        evidence_map: Mapping[str, Any],
        query: str,
        q_vec: Any = None,
        now: datetime | None = None,
        top_k: int = 12,
        correction_protect: bool = True,
    ) -> dict[str, float]:
        """Score a ReMe visible `Evidence` mapping directly, returning `{chunk_id: r4_score}`.

        Reuses `v12_bridge._get_or_build_v12_snapshot` for strict UTC anchoring of undated `.md`
        notes, safe dense-vector alignment (falling back cleanly to lexical/graph/temporal when
        embeddings are absent), and process-wide snapshot LRU caching.
        """
        if not evidence_map or not isinstance(query, str) or not query.strip():
            return {}
        eff_now = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        snapshot, eff_q_vec, now_str, _cache_hit = v12_bridge._get_or_build_v12_snapshot(
            evidence_map,
            now=eff_now,
            q_vec=q_vec,
        )
        cfg_120 = MultiPathConfig.for_pool(120)
        mp_res = snapshot.mp_index.retrieve(query, eff_q_vec, now_str, cfg=cfg_120)
        cands = build_reranker_candidates(mp_res, None, mp_res.elig_global_indices)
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
        turn_vecs = snapshot.mp_index.turn_vecs if snapshot.has_dense_vecs else None
        deduped_tids = self._apply_dedup(
            cands,
            raw_scores,
            turn_vecs,
            top_k=top_k,
            correction_protect=correction_protect,
        )

        out: dict[str, float] = {}
        top_set: set[int] = set()
        for rank, tid in enumerate(deduped_tids):
            tid_i = int(tid)
            cid = snapshot.tid_to_cid.get(tid_i)
            if cid is not None:
                top_set.add(tid_i)
                out[cid] = 100.0 - rank * 0.1
        for i, c in enumerate(cands):
            tid_i = int(c["tid"])
            if tid_i not in top_set:
                cid = snapshot.tid_to_cid.get(tid_i)
                if cid is not None:
                    out[cid] = float(raw_scores[i])
        return out
