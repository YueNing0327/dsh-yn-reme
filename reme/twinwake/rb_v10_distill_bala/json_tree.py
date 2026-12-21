"""Zero-dependency pure Python JSON GBDT inference engine & LightGBM exporter.

Compact JSON tree format (inspired by T11.json):
  - Internal node: [feature_idx: int, threshold: float, left_idx: int, right_idx: int]
    Routes left if x[feature_idx] <= threshold (or NaN -> default_left), else right.
  - Leaf node: [value: float]

Supports both raw-score regression (clip to [0, 1]) and logit-space regression (sigmoid).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Sequence


def _sigmoid(z: float) -> float:
    if z >= 0.0:
        ez = math.exp(-z)
        return 1.0 / (1.0 + ez)
    ez = math.exp(z)
    return ez / (1.0 + ez)


class PureJsonGBDT:
    """Zero-framework-dependency pure Python GBDT evaluator."""

    __slots__ = ("version", "features", "link", "base_score", "trees", "metadata")

    def __init__(self, payload: dict[str, Any]) -> None:
        self.version: str = str(payload.get("version", "pruner-gbdt-v1"))
        self.features: list[str] = list(payload["features"])
        self.link: str = str(payload.get("link", "clip01"))
        self.base_score: float = float(payload.get("base_score", 0.0))
        self.trees: list[list[list[Any]]] = payload["trees"]
        self.metadata: dict[str, Any] = dict(payload.get("metadata", {}))

    @classmethod
    def load(cls, path: str | Path) -> "PureJsonGBDT":
        raw = Path(path).read_bytes()
        return cls(json.loads(raw))

    def predict_raw_one(self, vec: Sequence[float]) -> float:
        total = self.base_score
        for tree in self.trees:
            idx = 0
            while True:
                node = tree[idx]
                if len(node) == 1:
                    total += node[0]
                    break
                # node = [feat_idx, threshold, left_idx, right_idx]
                v = vec[node[0]]
                if v <= node[1]:
                    idx = node[2]
                else:
                    idx = node[3]
        return total

    def predict_one(self, vec: Sequence[float]) -> float:
        raw = self.predict_raw_one(vec)
        if self.link == "sigmoid":
            return _sigmoid(raw)
        if self.link == "clip01":
            if raw <= 0.0:
                return 0.0
            if raw >= 1.0:
                return 1.0
            return raw
        return raw

    def predict_batch(self, mat: Sequence[Sequence[float]]) -> list[float]:
        trees = self.trees
        base = self.base_score
        link = self.link
        out: list[float] = []
        append = out.append
        for vec in mat:
            total = base
            for tree in trees:
                idx = 0
                while True:
                    node = tree[idx]
                    if len(node) == 1:
                        total += node[0]
                        break
                    if vec[node[0]] <= node[1]:
                        idx = node[2]
                    else:
                        idx = node[3]
            if link == "sigmoid":
                append(_sigmoid(total))
            elif link == "clip01":
                append(0.0 if total <= 0.0 else (1.0 if total >= 1.0 else total))
            else:
                append(total)
        return out


def _flatten_lgbm_node(
    node: dict[str, Any],
    out: list[list[Any]],
    round_digits: int = 6,
    thresh_digits: int | None = None,
) -> int:
    idx = len(out)
    if "leaf_value" in node:
        out.append([round(float(node["leaf_value"]), round_digits)])
        return idx
    # Reserve slot
    out.append([])
    left_idx = _flatten_lgbm_node(node["left_child"], out, round_digits, thresh_digits)
    right_idx = _flatten_lgbm_node(node["right_child"], out, round_digits, thresh_digits)
    feat_idx = int(node["split_feature"])
    td = round_digits if thresh_digits is None else thresh_digits
    thresh = round(float(node["threshold"]), td) if td is not None else float(node["threshold"])
    out[idx] = [feat_idx, thresh, left_idx, right_idx]
    return idx


def export_lightgbm_to_json(
    booster: Any,
    feature_names: list[str],
    out_path: str | Path,
    *,
    link: str = "clip01",
    base_score: float = 0.0,
    metadata: dict[str, Any] | None = None,
    round_digits: int = 6,
) -> dict[str, Any]:
    """Export a LightGBM Booster (or LGBMRegressor.booster_) to compact T11-style JSON."""
    dump = booster.dump_model()
    trees: list[list[list[Any]]] = []
    for tree_info in dump["tree_info"]:
        flat: list[list[Any]] = []
        _flatten_lgbm_node(tree_info["tree_structure"], flat, round_digits=round_digits)
        trees.append(flat)

    payload: dict[str, Any] = {
        "version": "pruner-gbdt-v1",
        "link": link,
        "base_score": round(float(base_score), round_digits),
        "features": list(feature_names),
        "num_trees": len(trees),
        "trees": trees,
        "metadata": metadata or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    Path(out_path).write_text(raw, encoding="utf-8")
    return payload


class PureJsonStackedGBDT:
    """Zero-dependency pure Python 2-stage stacked GBDT evaluator."""

    __slots__ = ("version", "stage1", "stage2", "metadata")

    def __init__(self, payload: dict[str, Any]) -> None:
        self.version: str = str(payload.get("version", "pruner-stacked-gbdt-v1"))
        self.stage1 = PureJsonGBDT(payload["stage1"])
        self.stage2 = PureJsonGBDT(payload["stage2"])
        self.metadata: dict[str, Any] = dict(payload.get("metadata", {}))

    @classmethod
    def load(cls, path: str | Path) -> "PureJsonStackedGBDT":
        raw = Path(path).read_bytes()
        return cls(json.loads(raw))

    def predict_block(self, stage1_feats: Sequence[Sequence[float]]) -> tuple[list[float], list[float]]:
        """Run Stage-1 + Stage-2 trajectory features + Stage-2 trees on one block.

        Returns (stage2_scores, stage1_scores).
        """
        from .stacked_features import build_stage2_block_features

        s1 = self.stage1.predict_batch(stage1_feats)
        f2 = build_stage2_block_features(s1, stage1_feats)
        s2 = self.stage2.predict_batch(f2)
        return s2, s1


def export_stacked_lightgbm_to_json(
    stage1_booster: Any,
    stage1_features: list[str],
    stage2_booster: Any,
    stage2_features: list[str],
    out_path: str | Path,
    *,
    stage1_link: str = "clip01",
    stage2_link: str = "clip01",
    metadata: dict[str, Any] | None = None,
    round_digits: int = 5,
) -> dict[str, Any]:
    """Export a 2-stage stacked LightGBM pair into a single compact <=50 KB JSON."""
    def _dump_trees(booster: Any, l_dig: int, t_dig: int) -> list[list[list[Any]]]:
        dump = booster.dump_model()
        trees: list[list[list[Any]]] = []
        for ti in dump["tree_info"]:
            flat: list[list[Any]] = []
            _flatten_lgbm_node(ti["tree_structure"], flat, round_digits=l_dig, thresh_digits=t_dig)
            trees.append(flat)
        return trees

    t1 = _dump_trees(stage1_booster, max(round_digits, 8), max(round_digits, 7))
    t2 = _dump_trees(stage2_booster, round_digits, None)
    payload: dict[str, Any] = {
        "version": "pruner-stacked-gbdt-v1",
        "stage1": {
            "version": "s1",
            "link": stage1_link,
            "base_score": 0.0,
            "features": list(stage1_features),
            "num_trees": len(t1),
            "trees": t1,
        },
        "stage2": {
            "version": "s2",
            "link": stage2_link,
            "base_score": 0.0,
            "features": list(stage2_features),
            "num_trees": len(t2),
            "trees": t2,
        },
        "metadata": metadata or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    Path(out_path).write_text(raw, encoding="utf-8")
    return payload

