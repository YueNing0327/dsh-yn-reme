#!/usr/bin/env python3
"""NextGen V12 Production Joint Reranker (46-dim OOD LambdaRank + Dual-Mode GBDT).

Architecture & Security Guarantees:
  - Zero third-party hard dependencies: runs with NumPy-accelerated `FastVectorizedGBDT`
    when NumPy is installed (`backend="numpy_vec"`, `< 1e-12` parity vs pure Python), and
    seamlessly falls back to 100% standard-library `PureJsonGBDT` (`backend="pure_python"`)
    on bare CPython 3.12+.
  - No training-corpus fixed vocabulary, no dataset-specific entity dict, no task labels.
  - Overflow-free positive scale normalization via exact binary exponent pre-scaling
    (`math.frexp`/`math.ldexp`) + unit-max scaling + continuous smooth variance damping
    (`sigma_eff = sqrt(sigma_norm^2 + eps^2)`, `eps = 1e-6`, zero hard-threshold cliffs).
  - Full LightGBM 7-field node semantics (`decision_type`, `default_left`, `missing_type`,
    `kZeroThreshold = 1.0000000180025095e-35`); safely routes `None`/`NaN`/`Inf`/`10**400`.
  - Strict candidate verification: reads visible text exclusively from candidate-carried
    immutable `turn_record`, rejects duplicate `turn_id`, verifies `content_fingerprint`,
    and accepts only authentic empty-slot `WeakKeyDictionary`-backed `TrustedTokCache`.
  - Pure-algorithmic CPU accelerations: automatic zero-split dead-feature pruning (7/46),
    Top-48 coarse cascade for lazy sentence/span heavy features, and `argpartition` Top-K.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from pathlib import Path
from typing import Any, Sequence

from ._reranker_features import (
    FEATURE_NAMES_V3_FULL,
    Z_CLIP_HI,
    Z_CLIP_LO,
    _FUSION_SMOOTH_EPS,
    _HAS_NUMPY,
    _SMOOTH_VAR_EPS,
    _TRUSTED_TOK_SENTINEL,
    _ZERO_THRESH_LGBM,
    _clip,
    _damped_dimensionless_z,
    _extract_cap_entities,
    _extract_query_content_tokens,
    _is_trusted_tok_cache,
    _max_sentence_idf_cov,
    _median_sorted,
    _min_span_proximity,
    _normalize_pool_values,
    _safe_float,
    _safe_str,
    _scaled_pool_stats,
    _sigmoid,
    argpartition_topk_order,
    build_reranker_candidates,
    compute_turn_content_fingerprint,
    extract_joint_pool_features,
    get_zero_split_features,
    np,
    parse_ascii_int_id,
    tokenize_lexical,
)

__all__ = [
    "FEATURE_NAMES_V3_FULL",
    "FROZEN_GREEN_NUM_TREES",
    "FROZEN_GREEN_VERSION",
    "Z_CLIP_HI",
    "Z_CLIP_LO",
    "FastVectorizedGBDT",
    "ModelWeightError",
    "PureJsonGBDT",
    "_FUSION_SMOOTH_EPS",
    "_HAS_NUMPY",
    "_SMOOTH_VAR_EPS",
    "_TRUSTED_TOK_SENTINEL",
    "_ZERO_THRESH_LGBM",
    "_clip",
    "_damped_dimensionless_z",
    "_extract_cap_entities",
    "_extract_query_content_tokens",
    "_is_trusted_tok_cache",
    "_max_sentence_idf_cov",
    "_median_sorted",
    "_min_span_proximity",
    "_normalize_pool_values",
    "_safe_float",
    "_safe_str",
    "_scaled_pool_stats",
    "_sigmoid",
    "argpartition_topk_order",
    "build_reranker_candidates",
    "compute_turn_content_fingerprint",
    "extract_joint_pool_features",
    "get_zero_split_features",
    "np",
    "parse_ascii_int_id",
    "rerank_joint_candidates",
    "tokenize_lexical",
]


class ModelWeightError(RuntimeError):
    """Raised when a GBDT weight payload is missing, malformed, or schema-invalid.

    Inherits from `RuntimeError` (never `ValueError` or `TypeError`) so adapter layers can
    cleanly distinguish corrupted model weights from caller input-contract violations.
    """


# ---------------------------------------------------------------------------
# Pure Python GBDT Evaluator (100% Standard Library)
# ---------------------------------------------------------------------------

FROZEN_GREEN_VERSION = "reranker-gbdt-v4.7-green"
FROZEN_GREEN_NUM_TREES = 50


def _validate_finite_weight_number(val: Any, ctx: str) -> float:
    """Validate that a weight scalar (leaf, threshold, base_score) is a finite int/float (not bool/str/None)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ModelWeightError(f"[ModelWeight] {ctx} must be finite int/float, got {type(val).__name__}: {val!r}")
    try:
        fv = float(val)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ModelWeightError(f"[ModelWeight] {ctx} cannot be converted to finite float: {exc}") from exc
    if not math.isfinite(fv):
        raise ModelWeightError(f"[ModelWeight] {ctx} must be finite, got {val!r}")
    return fv


def _validate_single_tree(ti: int, tree: Any, n_features: int) -> list[list[Any]]:
    if not isinstance(tree, list) or len(tree) == 0:
        raise ModelWeightError(f"[ModelWeight] trees[{ti}] must be a non-empty list of nodes")
    n_nodes = len(tree)
    norm_tree: list[list[Any]] = []
    for ni, node in enumerate(tree):
        if not isinstance(node, (list, tuple)):
            raise ModelWeightError(f"[ModelWeight] trees[{ti}][{ni}] must be a list, got {type(node).__name__}")
        nlen = len(node)
        if nlen == 1:
            leaf_val = _validate_finite_weight_number(node[0], f"trees[{ti}][{ni}] leaf")
            norm_tree.append([leaf_val])
        elif nlen == 7:
            f_idx = node[0]
            if isinstance(f_idx, bool) or not isinstance(f_idx, int) or f_idx < 0 or f_idx >= n_features:
                raise ModelWeightError(
                    f"[ModelWeight] trees[{ti}][{ni}] feature_idx out of range [0, {n_features}): {f_idx!r}",
                )
            thresh = _validate_finite_weight_number(node[1], f"trees[{ti}][{ni}] threshold")
            l_idx = node[2]
            r_idx = node[3]
            if isinstance(l_idx, bool) or not isinstance(l_idx, int) or l_idx < 0 or l_idx >= n_nodes:
                raise ModelWeightError(
                    f"[ModelWeight] trees[{ti}][{ni}] left_idx out of range [0, {n_nodes}): {l_idx!r}",
                )
            if isinstance(r_idx, bool) or not isinstance(r_idx, int) or r_idx < 0 or r_idx >= n_nodes:
                raise ModelWeightError(
                    f"[ModelWeight] trees[{ti}][{ni}] right_idx out of range [0, {n_nodes}): {r_idx!r}",
                )
            def_left = node[4]
            if not isinstance(def_left, bool) and not (isinstance(def_left, int) and def_left in (0, 1)):
                raise ModelWeightError(
                    f"[ModelWeight] trees[{ti}][{ni}] default_left must be bool/0/1, got {def_left!r}",
                )
            dec_type = node[5]
            if dec_type not in ("<=", "<"):
                raise ModelWeightError(f"[ModelWeight] trees[{ti}][{ni}] invalid decision_type: {dec_type!r}")
            miss_type = node[6]
            if miss_type not in ("None", "NaN", "Zero"):
                raise ModelWeightError(f"[ModelWeight] trees[{ti}][{ni}] invalid missing_type: {miss_type!r}")
            norm_tree.append([f_idx, thresh, l_idx, r_idx, bool(def_left), dec_type, miss_type])
        else:
            raise ModelWeightError(
                f"[ModelWeight] trees[{ti}][{ni}] invalid node length {nlen} " "(expected 1 leaf or 7 internal fields)",
            )

    parent_count = [0] * n_nodes
    for ni, nd in enumerate(norm_tree):
        if len(nd) == 7:
            l_c, r_c = nd[2], nd[3]
            if l_c == r_c:
                raise ModelWeightError(
                    f"[ModelWeight] Shared child node in trees[{ti}][{ni}]: left_idx == right_idx == {l_c}",
                )
            parent_count[l_c] += 1
            parent_count[r_c] += 1
    if parent_count[0] != 0:
        raise ModelWeightError(
            f"[ModelWeight] Root node 0 in trees[{ti}] must have in-degree 0, got {parent_count[0]}",
        )
    for ni in range(1, n_nodes):
        if parent_count[ni] != 1:
            raise ModelWeightError(
                f"[ModelWeight] Strict tree topology violated in trees[{ti}]: "
                f"node {ni} has parent_count={parent_count[ni]} (expected 1)",
            )
    return norm_tree


def _validate_gbdt_payload(
    payload: Any,
    *,
    expected_num_trees: int | None = None,
) -> tuple[str, list[str], str, float, list[list[list[Any]]], dict[str, Any]]:
    """Strictly validate GBDT weight payload schema; raise `ModelWeightError` on any corruption."""
    if not isinstance(payload, Mapping):
        raise ModelWeightError(f"[ModelWeight] Top-level payload must be a JSON object, got {type(payload).__name__}")

    if "features" not in payload:
        raise ModelWeightError("[ModelWeight] Missing required key 'features'")
    raw_features = payload["features"]
    if not isinstance(raw_features, list) or len(raw_features) == 0:
        raise ModelWeightError("[ModelWeight] 'features' must be a non-empty list of feature names")
    features: list[str] = []
    seen_feats: set[str] = set()
    for i, f in enumerate(raw_features):
        if not isinstance(f, str) or not f:
            raise ModelWeightError(f"[ModelWeight] features[{i}] must be a non-empty str, got {type(f).__name__}")
        if f in seen_feats:
            raise ModelWeightError(f"[ModelWeight] Duplicate feature name in weights: {f!r}")
        seen_feats.add(f)
        features.append(f)
    if len(features) != len(FEATURE_NAMES_V3_FULL) or seen_feats != set(FEATURE_NAMES_V3_FULL):
        raise ModelWeightError(
            f"[ModelWeight] Feature contract mismatch: expected {len(FEATURE_NAMES_V3_FULL)} V3_FULL features, "
            f"got {len(features)}",
        )
    n_features = len(features)

    if "trees" not in payload:
        raise ModelWeightError("[ModelWeight] Missing required key 'trees'")
    raw_trees = payload["trees"]
    if not isinstance(raw_trees, list) or len(raw_trees) == 0:
        raise ModelWeightError("[ModelWeight] 'trees' must be a non-empty list (>= 1 tree)")

    if "num_trees" not in payload:
        raise ModelWeightError("[ModelWeight] Missing required key 'num_trees'")
    decl_nt = payload["num_trees"]
    if type(decl_nt) is not int or decl_nt <= 0:
        raise ModelWeightError(f"[ModelWeight] Invalid 'num_trees' declaration: {decl_nt!r}")
    if len(raw_trees) != decl_nt:
        raise ModelWeightError(
            f"[ModelWeight] Tree count mismatch: declared num_trees={decl_nt}, actual len(trees)={len(raw_trees)}",
        )

    if "metadata" not in payload or not isinstance(payload["metadata"], Mapping) or len(payload["metadata"]) == 0:
        raise ModelWeightError("[ModelWeight] Missing or invalid required non-empty object 'metadata'")
    metadata = dict(payload["metadata"])

    for meta_key in ("num_trees", "n_trees"):
        if meta_key in metadata:
            m_nt = metadata[meta_key]
            if type(m_nt) is not int or m_nt != len(raw_trees):
                raise ModelWeightError(
                    f"[ModelWeight] metadata.{meta_key}={m_nt!r} does not match len(trees)={len(raw_trees)}",
                )

    if "n_features" in metadata:
        m_nf = metadata["n_features"]
        if type(m_nf) is not int or m_nf != n_features:
            raise ModelWeightError(
                f"[ModelWeight] metadata.n_features={m_nf!r} does not match len(features)={n_features}",
            )

    if "config" not in metadata or not isinstance(metadata["config"], Mapping):
        raise ModelWeightError(
            f"[ModelWeight] Missing or invalid required object 'metadata.config' "
            f"(got {type(metadata.get('config')).__name__})",
        )
    meta_cfg = metadata["config"]
    if "n_estimators" not in meta_cfg:
        raise ModelWeightError("[ModelWeight] Missing required key 'metadata.config.n_estimators'")
    cfg_nt = meta_cfg["n_estimators"]
    if type(cfg_nt) is not int or cfg_nt <= 0:
        raise ModelWeightError(
            f"[ModelWeight] Invalid 'metadata.config.n_estimators': expected positive int, got {cfg_nt!r}",
        )
    if cfg_nt != len(raw_trees):
        raise ModelWeightError(
            f"[ModelWeight] metadata.config.n_estimators={cfg_nt!r} does not match len(trees)={len(raw_trees)}",
        )

    raw_link = payload.get("link", "raw")
    if not isinstance(raw_link, str) or raw_link not in ("raw", "sigmoid", "clip01"):
        raise ModelWeightError(f"[ModelWeight] Unsupported link function: {raw_link!r}")

    base_score = _validate_finite_weight_number(payload.get("base_score", 0.0), "base_score")

    raw_version = payload.get("version", "v12-reranker-gbdt")
    if not isinstance(raw_version, str) or not raw_version:
        raise ModelWeightError(f"[ModelWeight] Invalid 'version': {raw_version!r}")

    if raw_version == FROZEN_GREEN_VERSION and len(raw_trees) != FROZEN_GREEN_NUM_TREES:
        raise ModelWeightError(
            f"[ModelWeight] Frozen model version {FROZEN_GREEN_VERSION!r} requires exactly "
            f"{FROZEN_GREEN_NUM_TREES} trees, got {len(raw_trees)}",
        )
    if expected_num_trees is not None:
        if type(expected_num_trees) is not int or expected_num_trees <= 0:
            raise ModelWeightError(f"[ModelWeight] Invalid expected_num_trees: {expected_num_trees!r}")
        if len(raw_trees) != expected_num_trees:
            raise ModelWeightError(
                f"[ModelWeight] Expected exactly {expected_num_trees} trees for frozen release model, "
                f"got {len(raw_trees)}",
            )

    validated_trees: list[list[list[Any]]] = []
    for ti, tree in enumerate(raw_trees):
        norm_tree = _validate_single_tree(ti, tree, n_features)
        n_nodes = len(norm_tree)

        # Iterative 3-color cycle detection & full-node reachability check from root node 0
        state = [0] * n_nodes  # 0=unvisited, 1=visiting, 2=done
        stack: list[tuple[int, int]] = [(0, 0)]
        while stack:
            curr, phase = stack.pop()
            if phase == 0:
                if state[curr] == 2:
                    continue
                if state[curr] == 1:
                    raise ModelWeightError(f"[ModelWeight] Cycle detected in trees[{ti}] at node {curr}")
                state[curr] = 1
                stack.append((curr, 1))
                nd = norm_tree[curr]
                if len(nd) == 7:
                    l_c, r_c = nd[2], nd[3]
                    if state[l_c] == 1 or state[r_c] == 1:
                        raise ModelWeightError(f"[ModelWeight] Cycle detected in trees[{ti}] from node {curr}")
                    if state[r_c] == 0:
                        stack.append((r_c, 0))
                    if state[l_c] == 0:
                        stack.append((l_c, 0))
            else:
                state[curr] = 2

        visited_count = sum(1 for s in state if s == 2)
        if visited_count != n_nodes:
            unreachable = [ni for ni, s in enumerate(state) if s != 2]
            raise ModelWeightError(
                f"[ModelWeight] Unreachable node(s) detected in trees[{ti}]: "
                f"visited={visited_count} != total={n_nodes} (sample={unreachable[:8]})",
            )

        validated_trees.append(norm_tree)

    return raw_version, features, raw_link, base_score, validated_trees, metadata


class PureJsonGBDT:
    """Zero-dependency pure Python GBDT evaluator with full LightGBM 7-field split/NaN semantics.

    Strictly validates the entire weight schema at initialization time, raising `ModelWeightError`
    on any missing/corrupt structure, mismatched `num_trees`, invalid leaf/threshold, or cycle.
    """

    __slots__ = ("version", "features", "link", "base_score", "trees", "metadata", "zero_split_features")

    def __init__(self, payload: dict[str, Any], *, expected_num_trees: int | None = None) -> None:
        version, features, link, base_score, trees, metadata = _validate_gbdt_payload(
            payload,
            expected_num_trees=expected_num_trees,
        )
        self.version: str = version
        self.features: list[str] = features
        self.link: str = link
        self.base_score: float = base_score
        self.trees: list[list[list[Any]]] = trees
        self.metadata: dict[str, Any] = metadata
        self.zero_split_features: frozenset[str] = get_zero_split_features(self)

    @property
    def backend(self) -> str:
        """Return backend identifier (`pure_python`)."""
        return "pure_python"

    @classmethod
    def load(cls, path: str | Path, *, expected_num_trees: int | None = None) -> "PureJsonGBDT":
        """Load and validate a pure-Python GBDT model from a JSON weight file."""
        return cls(json.loads(Path(path).read_bytes()), expected_num_trees=expected_num_trees)

    @staticmethod
    def _eval_tree(tree: list[list[Any]], vec: Sequence[Any]) -> float:
        idx = 0
        isfinite = math.isfinite
        while True:
            node = tree[idx]
            nlen = len(node)
            if nlen == 1:
                return float(node[0])

            raw_v = vec[node[0]]
            thresh = node[1]
            left_idx = node[2]
            right_idx = node[3]

            if nlen >= 7:
                default_left = bool(node[4])
                dec_type = node[5]
                miss_type = node[6]
            else:
                default_left = True
                dec_type = "<="
                miss_type = "None"

            if raw_v is None:
                is_missing = True
                v = 0.0
            else:
                try:
                    v = float(raw_v)
                    is_missing = not isfinite(v)
                except (TypeError, ValueError, OverflowError):
                    is_missing = True
                    v = 0.0

            if not is_missing and abs(v) <= _ZERO_THRESH_LGBM:
                if miss_type == "Zero":
                    is_missing = True
                else:
                    v = 0.0

            if is_missing:
                if miss_type == "None":
                    v = 0.0
                else:
                    idx = left_idx if default_left else right_idx
                    continue

            if dec_type == "<":
                idx = left_idx if v < thresh else right_idx
            else:
                idx = left_idx if v <= thresh else right_idx

    def _validate_vec(self, vec: Sequence[Any]) -> None:
        n_expected = len(self.features)
        ndim = getattr(vec, "ndim", None)
        if ndim is not None and ndim != 1:
            raise ValueError(
                f"[A07] Feature vector must be 1D of length {n_expected}, "
                f"got {ndim}D shape {getattr(vec, 'shape', None)}",
            )
        if isinstance(vec, (str, bytes, Mapping)):
            raise ValueError(f"[A07] Feature vector must be a 1D numeric sequence of length {n_expected}")
        try:
            n_got = len(vec)
        except TypeError as exc:
            raise ValueError(f"Feature vector must be a sequence of length {n_expected}") from exc
        if n_got != n_expected:
            raise ValueError(f"Feature dimension mismatch: expected {n_expected}, got {n_got}")
        for idx_c, item in enumerate(vec):
            if isinstance(item, (list, tuple, dict, set)) or (getattr(item, "ndim", 0) not in (0, None)):
                raise ValueError(
                    f"[A07] Feature element at index {idx_c} must be scalar, got non-scalar {type(item).__name__}",
                )

    def predict_one(self, vec: Sequence[Any]) -> float:
        """Score a single validated 1D feature vector."""
        self._validate_vec(vec)
        total = self.base_score
        eval_tree = self._eval_tree
        for tree in self.trees:
            total += eval_tree(tree, vec)
        if not math.isfinite(total):
            raise ModelWeightError(f"[ModelWeight] Non-finite GBDT prediction produced: {total}")
        if self.link == "sigmoid":
            return _sigmoid(total)
        if self.link == "clip01":
            return _clip(total, 0.0, 1.0)
        return total

    def predict_batch(self, mat: Sequence[Sequence[Any]]) -> list[float]:
        """Score a 2D batch of feature vectors and return a list of floats."""
        mat_ndim = getattr(mat, "ndim", None)
        if mat_ndim is not None and mat_ndim != 2:
            raise ValueError(
                f"[A07] predict_batch expects a 2D matrix, got {mat_ndim}D shape {getattr(mat, 'shape', None)}",
            )
        if len(mat) == 0:
            return []
        trees = self.trees
        base = self.base_score
        link = self.link
        eval_tree = self._eval_tree
        out: list[float] = []
        append = out.append
        for row_i, vec in enumerate(mat):
            try:
                self._validate_vec(vec)
            except ValueError as exc:
                raise ValueError(f"Invalid feature vector at row {row_i}: {exc}") from exc
            total = base
            for tree in trees:
                total += eval_tree(tree, vec)
            if not math.isfinite(total):
                raise ModelWeightError(f"[ModelWeight] Non-finite GBDT prediction produced at row {row_i}: {total}")
            if link == "sigmoid":
                append(_sigmoid(total))
            elif link == "clip01":
                append(_clip(total, 0.0, 1.0))
            else:
                append(total)
        return out


# ---------------------------------------------------------------------------
# Dual-Mode Vectorized GBDT Evaluator (NumPy Accelerated + Pure-Python Fallback)
# ---------------------------------------------------------------------------


class FastVectorizedGBDT:
    """Compiled NumPy batch evaluator for `PureJsonGBDT` with `< 1e-12` parity.

    Automatically uses compiled NumPy arrays (`backend="numpy_vec"`) when NumPy is
    available, and seamlessly falls back to `PureJsonGBDT` (`backend="pure_python"`)
    when running on bare Python without NumPy.
    """

    def __init__(
        self,
        payload: dict[str, Any],
        *,
        force_pure_python: bool = False,
        expected_num_trees: int | None = None,
    ) -> None:
        self._py_model = PureJsonGBDT(payload, expected_num_trees=expected_num_trees)
        self.version: str = self._py_model.version
        self.features: list[str] = list(self._py_model.features)
        self.n_features: int = len(self.features)
        self.link: str = self._py_model.link
        self.base_score: float = float(self._py_model.base_score)
        self.trees: list[list[list[Any]]] = self._py_model.trees
        self.metadata: dict[str, Any] = dict(self._py_model.metadata)
        self.zero_split_features: frozenset[str] = self._py_model.zero_split_features
        self.active_feature_indices: tuple[int, ...] = tuple(
            i for i, f in enumerate(self.features) if f not in self.zero_split_features
        )
        self.n_trees: int = len(self.trees)
        self._use_numpy: bool = bool(_HAS_NUMPY and not force_pure_python)

        if self._use_numpy:
            max_nodes = max((len(t) for t in self.trees), default=1)
            self._feat_idx = np.zeros((self.n_trees, max_nodes), dtype=np.int32)
            self._thresh = np.zeros((self.n_trees, max_nodes), dtype=np.float64)
            self._left = np.zeros((self.n_trees, max_nodes), dtype=np.int32)
            self._right = np.zeros((self.n_trees, max_nodes), dtype=np.int32)
            self._leaf_val = np.zeros((self.n_trees, max_nodes), dtype=np.float64)
            self._is_leaf = np.ones((self.n_trees, max_nodes), dtype=np.bool_)
            self._default_left = np.ones((self.n_trees, max_nodes), dtype=np.bool_)
            self._is_lt = np.zeros((self.n_trees, max_nodes), dtype=np.bool_)
            self._miss_mode = np.zeros((self.n_trees, max_nodes), dtype=np.int8)

            max_depth = 0
            for ti, tree in enumerate(self.trees):
                depths = {0: 0}
                for ni, node in enumerate(tree):
                    d = depths.get(ni, 0)
                    if len(node) == 1:
                        self._is_leaf[ti, ni] = True
                        self._leaf_val[ti, ni] = float(node[0])
                        self._left[ti, ni] = ni
                        self._right[ti, ni] = ni
                        max_depth = max(max_depth, d)
                    else:
                        self._is_leaf[ti, ni] = False
                        self._feat_idx[ti, ni] = int(node[0])
                        self._thresh[ti, ni] = float(node[1])
                        l_idx = int(node[2])
                        r_idx = int(node[3])
                        self._left[ti, ni] = l_idx
                        self._right[ti, ni] = r_idx
                        depths[l_idx] = d + 1
                        depths[r_idx] = d + 1
                        if len(node) >= 7:
                            self._default_left[ti, ni] = bool(node[4])
                            self._is_lt[ti, ni] = node[5] == "<"
                            mt = node[6]
                            self._miss_mode[ti, ni] = 1 if mt == "NaN" else (2 if mt == "Zero" else 0)
                        else:
                            self._default_left[ti, ni] = True
                            self._is_lt[ti, ni] = False
                            self._miss_mode[ti, ni] = 0
            self._max_depth = max_depth
            self._tree_arange = np.arange(self.n_trees, dtype=np.int32)
            self._has_any_lt = bool(np.any(self._is_lt))
            self._has_any_non_none_miss = bool(np.any(self._miss_mode != 0))

    @property
    def backend(self) -> str:
        """Return active backend identifier (`numpy_vec` or `pure_python`)."""
        return "numpy_vec" if self._use_numpy else "pure_python"

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        force_pure_python: bool = False,
        expected_num_trees: int | None = None,
    ) -> "FastVectorizedGBDT":
        """Load and validate a dual-mode GBDT model from a JSON weight file."""
        return cls(
            json.loads(Path(path).read_bytes()),
            force_pure_python=force_pure_python,
            expected_num_trees=expected_num_trees,
        )

    @property
    def pure_python_model(self) -> PureJsonGBDT:
        """Return the paired pure-Python reference `PureJsonGBDT` instance."""
        return self._py_model

    def _to_validated_array(self, mat: Any) -> Any:
        if isinstance(mat, np.ndarray):
            if mat.ndim != 2:
                raise ValueError(
                    f"[A07] predict_batch expects a 2D matrix, got {mat.ndim}D shape {mat.shape}",
                )
            if mat.shape[1] != self.n_features:
                raise ValueError(
                    f"Feature dimension mismatch: expected {self.n_features}, got {mat.shape[1]}",
                )
            if mat.dtype == np.float64:
                return mat
            try:
                return mat.astype(np.float64, copy=False)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"[A07] Invalid numeric matrix: {exc}") from exc

        n_rows = len(mat)
        if n_rows == 0:
            return np.zeros((0, self.n_features), dtype=np.float64)
        try:
            arr = np.asarray(mat, dtype=np.float64)
            if arr.ndim == 2 and arr.shape == (n_rows, self.n_features):
                return arr
        except (TypeError, ValueError, OverflowError):
            pass
        out = np.empty((n_rows, self.n_features), dtype=np.float64)
        for r_i, row in enumerate(mat):
            getattr(self._py_model, "_validate_vec")(row)
            for c_i, val in enumerate(row):
                if val is None:
                    out[r_i, c_i] = np.nan
                else:
                    try:
                        fv = float(val)
                        out[r_i, c_i] = fv if math.isfinite(fv) else np.nan
                    except (TypeError, ValueError, OverflowError):
                        out[r_i, c_i] = np.nan
        return out

    def predict_batch_array(self, mat: Any) -> Any:
        """Batch prediction returning 1D float64 NumPy array (or `list[float]` when NumPy absent)."""
        if not self._use_numpy:
            return self._py_model.predict_batch(mat)
        X = self._to_validated_array(mat)
        n_samples = X.shape[0]
        if n_samples == 0:
            return np.zeros(0, dtype=np.float64)
        if self.n_trees == 0:
            totals = np.full(n_samples, self.base_score, dtype=np.float64)
        else:
            all_finite = bool(np.all(np.isfinite(X)))
            nodes = np.zeros((n_samples, self.n_trees), dtype=np.int32)
            t_idx = self._tree_arange[None, :]
            row_idx = np.arange(n_samples, dtype=np.int32)[:, None]

            if all_finite and not self._has_any_lt and not self._has_any_non_none_miss:
                X_clean = np.where(np.abs(X) <= _ZERO_THRESH_LGBM, 0.0, X)
                for _ in range(self._max_depth):
                    f_idx = self._feat_idx[t_idx, nodes]
                    vals = X_clean[row_idx, f_idx]
                    thr = self._thresh[t_idx, nodes]
                    go_left = vals <= thr
                    nxt = np.where(go_left, self._left[t_idx, nodes], self._right[t_idx, nodes])
                    nodes = np.where(self._is_leaf[t_idx, nodes], nodes, nxt)
            else:
                is_fin = np.isfinite(X)
                for _ in range(self._max_depth):
                    leaf_mask = self._is_leaf[t_idx, nodes]
                    f_idx = self._feat_idx[t_idx, nodes]
                    raw_vals = X[row_idx, f_idx]
                    fin_mask = is_fin[row_idx, f_idx]
                    is_miss = ~fin_mask
                    vals = np.where(fin_mask, raw_vals, 0.0)

                    mm = self._miss_mode[t_idx, nodes]
                    is_zero = (~is_miss) & (np.abs(vals) <= _ZERO_THRESH_LGBM)
                    is_miss = is_miss | (is_zero & (mm == 2))
                    vals = np.where(is_zero & (mm != 2), 0.0, vals)

                    route_default = is_miss & (mm != 0)
                    vals = np.where(is_miss & (mm == 0), 0.0, vals)

                    thr = self._thresh[t_idx, nodes]
                    is_lt = self._is_lt[t_idx, nodes]
                    cmp_left = np.where(is_lt, vals < thr, vals <= thr)
                    go_left = np.where(route_default, self._default_left[t_idx, nodes], cmp_left)
                    nxt = np.where(go_left, self._left[t_idx, nodes], self._right[t_idx, nodes])
                    nodes = np.where(leaf_mask, nodes, nxt)

            leaf_vals = self._leaf_val[t_idx, nodes]
            totals = self.base_score + leaf_vals.sum(axis=1)

        if not np.all(np.isfinite(totals)):
            raise ModelWeightError("[ModelWeight] Non-finite GBDT prediction produced")

        if self.link == "sigmoid":
            pos = totals >= 0.0
            out = np.empty_like(totals)
            out[pos] = 1.0 / (1.0 + np.exp(-np.minimum(totals[pos], 60.0)))
            ez = np.exp(np.maximum(totals[~pos], -60.0))
            out[~pos] = ez / (1.0 + ez)
            return out
        if self.link == "clip01":
            return np.clip(totals, 0.0, 1.0)
        return totals

    def predict_batch(self, mat: Any) -> list[float]:
        """Score a 2D batch of feature vectors and return a Python list of floats."""
        res = self.predict_batch_array(mat)
        return res.tolist() if _HAS_NUMPY and isinstance(res, np.ndarray) else list(res)

    def predict_one(self, vec: Sequence[Any]) -> float:
        """Score a single validated 1D feature vector."""
        getattr(self._py_model, "_validate_vec")(vec)
        if not self._use_numpy:
            return self._py_model.predict_one(vec)
        return float(self.predict_batch_array([vec])[0])

    def verify_parity_against_python(self, mat: Any, tol: float = 1e-12) -> float:
        """Assert max absolute error vs pure Python `PureJsonGBDT` is strictly `< tol`."""
        fast_sc = self.predict_batch(mat)
        py_sc = self._py_model.predict_batch(mat)
        max_err = max((abs(a - b) for a, b in zip(fast_sc, py_sc)), default=0.0)
        if max_err >= tol:
            raise AssertionError(
                f"Vectorized GBDT parity failed: max_abs_err={max_err:.3e} >= tol={tol:.1e}",
            )
        return max_err


def rerank_joint_candidates(
    model: PureJsonGBDT | FastVectorizedGBDT,
    query: Any,
    candidates: Sequence[dict[str, Any]],
    idf_lookup: Mapping[str, float] | None,
    n_elig_turns: int,
    *,
    top_k: int = 12,
    coarse_top_k: int = 48,
    quota_mode: str = "none",
) -> tuple[list[int], list[float]]:
    """Rerank candidate pool and return `(ordered_indices, scores)` (default `quota_mode='none'`)."""
    del quota_mode  # Reserved for API parity; production champion uses pure score ranking.
    if not candidates or top_k <= 0:
        return [], []
    dead_feats = getattr(model, "zero_split_features", frozenset())
    prefer_np = bool(_HAS_NUMPY and isinstance(model, FastVectorizedGBDT) and model.backend == "numpy_vec")
    feats, _ = extract_joint_pool_features(
        query,
        candidates,
        idf_lookup,
        n_elig_turns,
        feature_names=model.features,
        dead_features=dead_feats,
        coarse_top_k=coarse_top_k,
        prefer_numpy=prefer_np,
    )
    if isinstance(model, FastVectorizedGBDT):
        scores_raw = model.predict_batch_array(feats)
        scores_list = scores_raw.tolist() if (_HAS_NUMPY and isinstance(scores_raw, np.ndarray)) else list(scores_raw)
    else:
        scores_raw = model.predict_batch(feats)
        scores_list = list(scores_raw)
    tids = [int(c["tid"]) for c in candidates]
    order = argpartition_topk_order(scores_raw, tids, top_k)
    return order, scores_list
