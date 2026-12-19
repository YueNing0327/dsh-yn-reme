"""Small, per-request kernel over authorized candidate and witness vectors.

All similarities refer to unmodified original utterances. The kernel is
discarded after the request. No model calls and no text or vector caches.
"""
from __future__ import annotations

import numpy as np


RIDGE = 0.09


def _decay(scores):
    """Rank confidence independent of a global similarity scale."""
    if not len(scores):
        return np.empty(0)
    others = np.sort(scores)
    higher = len(others) - np.searchsorted(others, scores, side="right")
    rank = np.reciprocal(np.sqrt(1.0 + higher * 0.80))
    center = float(np.median(scores))
    spread = max(0.055, float(np.quantile(scores, 0.90)) - center)
    separation = np.clip((scores - center) / spread, 0.0, 1.0)
    # Rank by itself cannot turn an all-noise pool into certain relevance.
    return rank * 0.55 + separation * 0.45


class Residuals:
    """Regularized projection via rank-one updates of the Gram matrix."""

    def __init__(self, view, active, covered, focus):
        extra = sorted(set(active) - set(covered))
        self.ids = extra + sorted(covered)
        self.position = {n: i for i, n in enumerate(self.ids)}
        self.active_count = len(extra)
        query = np.asarray(view["query"], dtype=np.float32)
        values = np.stack([view["turns"][n] for n in self.ids]).astype(np.float32, copy=False)
        if (query.ndim != 1 or values.shape != (len(self.ids), len(query))
                or not np.isfinite(values).all() or not np.isfinite(query).all()):
            raise ValueError("invalid query or turn vectors")
        norm = np.einsum("ij,ij->i", values, values)
        if np.max(np.abs(norm - 1)) > 0.005 or abs(float(query @ query) - 1) > 0.005:
            raise ValueError("input vectors must be normalized")
        self.gram = np.einsum("ik,jk->ij", values, values, optimize=False).astype(np.float64)
        self.direct = np.einsum("ik,k->i", values, query, optimize=False).astype(np.float64)
        self.kernel = self.gram.copy()
        self.remainder = self.direct.copy()
        self.energy = 1.0
        indexes = [self.position[n] for n in sorted(covered)]
        self.best_original = max((float(self.direct[i]) for i in indexes), default=0)
        self.focus = {self.position[n] for n in focus if n in covered}
        self.witnesses = []
        self.prior_gains = []
        for n in sorted(covered, key=lambda item:(-self.direct[self.position[item]], item)):
            self.prior_gains.append(float(self.single_gain()[self.position[n]]))
            self.add([n])
        self.initial_energy = self.energy
        self.initial_gap = self.single_gain()
        self.direct_rank = _decay(self.direct)[:self.active_count]
        self.gap_rank = _decay(np.concatenate((self.initial_gap[:self.active_count],
                                               self.prior_gains)))[:self.active_count]
        self.bridge = np.zeros(len(extra))
        self.alignment = np.zeros(len(extra))
        self.conditioned = np.zeros(len(extra))
        self.conditioned_rank = np.zeros(len(extra))
        # Compare candidate-to-witness affinity after removing the shared
        # question direction. A question echo cannot create a strong bridge.
        orthogonal = self.gram - np.outer(self.direct, self.direct)
        remaining_norm = np.sqrt(np.maximum(orthogonal.diagonal(), 1.e-6))
        self.conditioned_gram = orthogonal / np.outer(remaining_norm, remaining_norm)
        self.overlap = np.zeros(len(extra))
        if indexes and extra:
            closeness = self.gram[:self.active_count, indexes]
            self.overlap = np.max(closeness, axis=1)
            for i, key in enumerate(indexes):
                affinity = max(0.0, float(self.direct[key]))
                if key not in self.focus and affinity < max(0.20, self.best_original - 0.10):
                    continue
                columns = closeness[:, i]
                through = _decay(columns) * np.clip(columns / 0.60, 0, 1)
                self.bridge = np.maximum(self.bridge, through * min(1.0, affinity / 0.5))
                self.alignment = np.maximum(self.alignment, columns)
                orthogonal_scores = self.conditioned_gram[:self.active_count, key]
                self.conditioned = np.maximum(self.conditioned, orthogonal_scores)
                self.conditioned_rank = np.maximum(self.conditioned_rank, _decay(orthogonal_scores))

    def add(self, numbers):
        for n in numbers:
            i = self.position[n]
            if i in self.witnesses:
                continue
            col = self.kernel[:, i].copy()
            inverse = 1.0 / (float(self.kernel[i, i]) + RIDGE)
            alignment = float(self.remainder[i])
            self.energy = max(0.0, self.energy - alignment * alignment * inverse)
            self.remainder -= col * (alignment * inverse)
            self.kernel -= np.outer(col, col) * inverse
            self.witnesses.append(i)

    def single_gain(self):
        # A negative coefficient means evidence in the opposite direction.
        # It cannot prove a positive contribution merely by being squared.
        return np.maximum(self.remainder, 0.0) ** 2 / (np.diag(self.kernel) + RIDGE)

    def pair_gain(self, i, j):
        """Incremental least squares support of two distinct turns, nonnegative weights."""
        left, right = float(self.remainder[i]), float(self.remainder[j])
        aa = float(self.kernel[i, i]) + RIDGE
        bb = float(self.kernel[j, j]) + RIDGE
        ab = float(self.kernel[i, j])
        solo = max(max(left, 0) ** 2 / aa, max(right, 0) ** 2 / bb)
        denominator = aa * bb - ab * ab
        if denominator <= 0 or left * bb < right * ab or right * aa < left * ab:
            return solo
        return max(solo, (left * left * bb + right * right * aa - 2 * left * right * ab) / denominator)

    def signals(self, number):
        i = self.position[number]
        return dict(similarity=float(self.direct[i]), direct_rank=float(self.direct_rank[i]),
                    initial_gain=float(self.initial_gap[i]), gain_rank=float(self.gap_rank[i]),
                    witness=float(self.overlap[i]), continuity=float(self.alignment[i]),
                    continuity_rank=float(self.bridge[i]), independent_link=float(self.conditioned[i]),
                    independent_rank=float(self.conditioned_rank[i]))
