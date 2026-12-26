#!/usr/bin/env python3
"""Internal 4-track retrieval structures for NextGen V12 Multi-Path Recall."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from functools import lru_cache
import math
from threading import Lock
from typing import Any, Sequence

from ._recall_temporal import (
    BROAD_SUMMARY_RE,
    _date_to_ordinal,
    _has_explicit_negated_cue,
    extract_temporal_anchors,
    has_broad_summary_cue,
    has_ordering_cue,
    has_temporal_cue,
)
from ._recall_utils import (
    _HAS_NUMPY,
    _extract_head_tokens,
    _extract_query_entities,
    _extract_turn_entities,
    _parse_utc_date,
    _py_dot,
    _py_mean_vec,
    _py_norm,
    _py_unit_vec,
    _safe_float,
    _safe_str,
    _sanitize_vec_1d,
    _sanitize_vec_2d,
    _vec_dim,
    np,
    tokenize_lexical,
)

# ---------------------------------------------------------------------------
# Track 1: Role-Aware Fielded BM25F (Built strictly on visible turns)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Track 1: Fielded BM25F (Dual-Mode NumPy / Pure Python)
# ---------------------------------------------------------------------------


class FieldedBM25FClean:
    """Fielded BM25F over visible turns (`user`, `head`, `assistant`) + flat BM25 fallback."""

    def __init__(
        self,
        turns: Sequence[Mapping[str, Any]],
        *,
        k1: float = 1.2,
        w_user: float = 1.85,
        b_user: float = 0.55,
        w_head: float = 0.90,
        b_head: float = 0.40,
        w_asst: float = 0.72,
        b_asst: float = 0.80,
        asst_char_cap: int = 900,
    ) -> None:
        self.n_docs = len(turns)
        self.k1 = float(k1)

        doc_tfs = []
        flat_fields: list[tuple[str, str]] = []
        len_u = [0.0] * self.n_docs
        len_h = [0.0] * self.n_docs
        len_a = [0.0] * self.n_docs
        df_counter: Counter[str] = Counter()

        for idx, t in enumerate(turns):
            user = _safe_str(t.get("user"))
            u_toks = tokenize_lexical(user)
            h_toks = _extract_head_tokens(t)
            assistant = _safe_str(t.get("assistant"))[:asst_char_cap]
            a_toks = tokenize_lexical(assistant)
            flat_fields.append((user, assistant))

            cu = Counter(u_toks)
            ch = Counter(h_toks)
            ca = Counter(a_toks)

            len_u[idx] = float(len(u_toks))
            len_h[idx] = float(len(h_toks))
            len_a[idx] = float(len(a_toks))

            # Reuse the same union in both passes, including its original term order.
            terms = tuple(set(cu.keys()) | set(ch.keys()) | set(ca.keys()))
            df_counter.update(terms)
            doc_tfs.append((cu, ch, ca, terms))

        avg_u = max((sum(len_u) / self.n_docs) if self.n_docs > 0 else 1.0, 1.0)
        avg_h = max((sum(len_h) / self.n_docs) if self.n_docs > 0 else 1.0, 1.0)
        avg_a = max((sum(len_a) / self.n_docs) if self.n_docs > 0 else 1.0, 1.0)

        self.idfs: dict[str, float] = {
            term: math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0) for term, df in df_counter.items()
        }

        norm_u = [(1.0 - b_user) + b_user * (lu / avg_u) for lu in len_u]
        norm_h = [(1.0 - b_head) + b_head * (lh / avg_h) for lh in len_h]
        norm_a = [(1.0 - b_asst) + b_asst * (la / avg_a) for la in len_a]

        raw_postings_idx: dict[str, list[int]] = defaultdict(list)
        raw_postings_val: dict[str, list[float]] = defaultdict(list)

        for idx, (cu, ch, ca, terms) in enumerate(doc_tfs):
            nu, nh, na = norm_u[idx], norm_h[idx], norm_a[idx]
            for term in terms:
                ptf = 0.0
                if term in cu:
                    ptf += w_user * (cu[term] / nu)
                if term in ch:
                    ptf += w_head * (ch[term] / nh)
                if term in ca:
                    ptf += w_asst * (ca[term] / na)
                if ptf > 0.0:
                    idf = self.idfs[term]
                    contrib = idf * (ptf * (k1 + 1.0)) / (ptf + k1)
                    raw_postings_idx[term].append(idx)
                    raw_postings_val[term].append(contrib)
        del doc_tfs

        if _HAS_NUMPY:
            self.postings: dict[str, tuple[Any, Any]] = {
                term: (
                    np.asarray(idxs, dtype=np.int32),
                    np.asarray(raw_postings_val[term], dtype=np.float64),
                )
                for term, idxs in raw_postings_idx.items()
            }
        else:
            self.postings = {
                term: (tuple(idxs), tuple(raw_postings_val[term])) for term, idxs in raw_postings_idx.items()
            }

        # R4 uses fielded scoring. Keep only the immutable, already truncated
        # fields for the optional flat scorer, never the caller's turn mappings.
        self._flat_fields = flat_fields
        self._flat_k1 = k1
        self._flat_lock = Lock()
        self._flat_postings: dict[str, tuple[Any, Any]] | None = None

    @property
    def flat_postings(self) -> dict[str, tuple[Any, Any]]:
        """Build the fallback once per visible index and publish only a complete result."""
        with self._flat_lock:
            if self._flat_postings is None:
                self._flat_postings = self._build_flat_postings()
                self._flat_fields.clear()
            return self._flat_postings

    def _build_flat_postings(self) -> dict[str, tuple[Any, Any]]:
        k1 = self._flat_k1
        flat_df: Counter[str] = Counter()
        flat_tfs: list[Counter[str]] = []
        len_flat = []
        for user, assistant in self._flat_fields:
            u_toks = tokenize_lexical(user)
            a_toks = tokenize_lexical(assistant)
            len_flat.append(float(len(u_toks)) + float(len(a_toks)))
            cf = Counter(u_toks)
            cf.update(a_toks)
            flat_tfs.append(cf)
            flat_df.update(cf.keys())
        avg_flat = max((sum(len_flat) / self.n_docs) if self.n_docs > 0 else 1.0, 1.0)
        b_flat = 0.75
        norm_flat = [(1.0 - b_flat) + b_flat * (lf / avg_flat) for lf in len_flat]
        flat_idfs = {term: math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0) for term, df in flat_df.items()}
        flat_idx_map: dict[str, list[int]] = defaultdict(list)
        flat_val_map: dict[str, list[float]] = defaultdict(list)
        for idx in range(self.n_docs):
            cf = flat_tfs[idx]
            nf = norm_flat[idx]
            for term, tf in cf.items():
                idf = flat_idfs[term]
                contrib = idf * (tf * (k1 + 1.0)) / (tf + k1 * nf)
                flat_idx_map[term].append(idx)
                flat_val_map[term].append(contrib)
        if _HAS_NUMPY:
            return {
                term: (
                    np.asarray(idxs, dtype=np.int32),
                    np.asarray(flat_val_map[term], dtype=np.float64),
                )
                for term, idxs in flat_idx_map.items()
            }
        return {term: (tuple(idxs), tuple(flat_val_map[term])) for term, idxs in flat_idx_map.items()}

    def score_all(self, query: Any) -> Any:
        """Compute fielded BM25F scores for all indexed turns against `query`."""
        if _HAS_NUMPY:
            scores = np.zeros(self.n_docs, dtype=np.float64)
            q_toks = tokenize_lexical(query)
            if not q_toks or self.n_docs == 0:
                return scores
            for term, qw in Counter(q_toks).items():
                entry = self.postings.get(term)
                if entry is None:
                    continue
                idxs, vals = entry
                if qw == 1:
                    scores[idxs] += vals
                else:
                    scores[idxs] += vals * float(qw)
            return scores
        scores_py = [0.0] * self.n_docs
        q_toks = tokenize_lexical(query)
        if not q_toks or self.n_docs == 0:
            return scores_py
        for term, qw in Counter(q_toks).items():
            entry = self.postings.get(term)
            if entry is None:
                continue
            idxs, vals = entry
            w = float(qw)
            for idx, val in zip(idxs, vals):
                scores_py[idx] += val * w
        return scores_py

    def score_single_field(self, query: Any) -> Any:
        """Compute flat single-field BM25 scores for all indexed turns against `query`."""
        if _HAS_NUMPY:
            scores = np.zeros(self.n_docs, dtype=np.float64)
            q_toks = tokenize_lexical(query)
            if not q_toks or self.n_docs == 0:
                return scores
            for term, qw in Counter(q_toks).items():
                entry = self.flat_postings.get(term)
                if entry is None:
                    continue
                idxs, vals = entry
                if qw == 1:
                    scores[idxs] += vals
                else:
                    scores[idxs] += vals * float(qw)
            return scores
        scores_py = [0.0] * self.n_docs
        q_toks = tokenize_lexical(query)
        if not q_toks or self.n_docs == 0:
            return scores_py
        for term, qw in Counter(q_toks).items():
            entry = self.flat_postings.get(term)
            if entry is None:
                continue
            idxs, vals = entry
            w = float(qw)
            for idx, val in zip(idxs, vals):
                scores_py[idx] += val * w
        return scores_py


class EntityPassageGraph2HopClean:
    """Symmetric 2-Step Bipartite PPR + Optional Coherence Gate + Entity-Temporal Index."""

    def __init__(
        self,
        turns: Sequence[dict[str, Any]],
        turn_sessions: Sequence[str],
        turn_vecs: Any = None,
        *,
        max_df_ratio: float = 0.08,
        max_df_abs: int = 55,
        degree_gamma: float = 0.7,
        passage_norm_beta: float = 0.5,
    ) -> None:
        self.n_docs = len(turns)
        self.turn_sessions = list(turn_sessions)
        self.degree_gamma = float(degree_gamma)
        self.passage_norm_beta = float(passage_norm_beta)

        max_df = min(max_df_abs, max(4, int(max_df_ratio * self.n_docs)))
        raw_e2p: dict[str, list[tuple[int, float]]] = defaultdict(list)

        for idx, t in enumerate(turns):
            ents = _extract_turn_entities(t)
            for e, w in ents.items():
                # The (max_df + 1)st occurrence already disqualifies an entity.
                plist = raw_e2p[e]
                if len(plist) <= max_df:
                    plist.append((idx, w))

        self.e2p: dict[str, list[tuple[int, float]]] = {}
        self.p2e: list[list[tuple[str, float]]] = [[] for _ in range(self.n_docs)]
        self.e_deg_penalty: dict[str, float] = {}
        self.e_idf: dict[str, float] = {}
        self.e_sorted_turns: dict[str, list[int]] = {}
        self.p_ent_set: list[set[str]] = [set() for _ in range(self.n_docs)]

        p_weight_sum = [0.0] * self.n_docs

        for e, plist in raw_e2p.items():
            df = len(plist)
            if df < 2 or df > max_df:
                continue
            first_session = self.turn_sessions[plist[0][0]]
            if all(self.turn_sessions[idx] == first_session for idx, _ in plist):
                continue
            idf = math.log((self.n_docs + 1.0) / (df + 0.5))
            deg_pen = df ** (-self.degree_gamma)
            self.e_deg_penalty[e] = deg_pen
            self.e_idf[e] = idf
            weighted_plist: list[tuple[int, float]] = []
            turn_list: list[int] = []
            for idx, w in plist:
                ew = w * idf
                weighted_plist.append((idx, ew))
                self.p2e[idx].append((e, ew))
                self.p_ent_set[idx].add(e)
                p_weight_sum[idx] += ew
                turn_list.append(idx)
            # A turn contributes at most once to an entity, in index order.
            self.e_sorted_turns[e] = turn_list
            self.e2p[e] = weighted_plist
        del raw_e2p

        self.p_weight_sum = p_weight_sum
        p_deg = [0.0] * self.n_docs
        pos_vals: list[float] = []
        for idx_p, w_p in enumerate(p_weight_sum):
            if w_p > 1e-12:
                val_p = w_p ** (-self.passage_norm_beta)
                p_deg[idx_p] = val_p
                pos_vals.append(val_p)
        if pos_vals:
            pos_vals.sort()
            m_pos = len(pos_vals)
            med_inv = pos_vals[m_pos >> 1] if (m_pos & 1) else 0.5 * (pos_vals[(m_pos >> 1) - 1] + pos_vals[m_pos >> 1])
            if med_inv > 1e-12:
                inv_med = 1.0 / med_inv
                for idx_p in range(self.n_docs):
                    if p_deg[idx_p] > 0.0:
                        p_deg[idx_p] *= inv_med
        self.p_deg_inv_beta: Any = np.asarray(p_deg, dtype=np.float64) if _HAS_NUMPY else p_deg

        self.e_list: list[str] = list(self.e2p.keys())
        self.e_to_id: dict[str, int] = {e: i for i, e in enumerate(self.e_list)}
        self._centroid_lock = Lock()
        self._centroid_inputs: tuple[Any, tuple[tuple[int, ...], ...]] | None = None
        self._coherence: Any = np.ones(len(self.e_list), dtype=np.float64) if _HAS_NUMPY else [1.0] * len(self.e_list)
        self._centroids: Any = None
        self.has_centroids: bool = False

        if turn_vecs is not None and self.n_docs > 0 and len(self.e_list) > 0:
            if (
                _HAS_NUMPY
                and isinstance(turn_vecs, np.ndarray)
                and turn_vecs.ndim == 2
                and len(turn_vecs) == self.n_docs
            ):
                # Validate and freeze now; the default path never uses the coherence gate.
                self._centroid_inputs = (
                    _sanitize_vec_2d(turn_vecs, self.n_docs),
                    tuple(tuple(self.e_sorted_turns[e]) for e in self.e_list),
                )
                self.has_centroids = True
                if len(self.e_list) < self.n_docs:
                    # Avoid retaining a large input matrix for a sparse graph.
                    self._ensure_centroids()
            elif not _HAS_NUMPY and isinstance(turn_vecs, (list, tuple)) and len(turn_vecs) == self.n_docs:
                dim = len(turn_vecs[0]) if turn_vecs else 1
                unit_vecs_py = [_py_unit_vec(v) for v in turn_vecs]
                centroids_py: list[list[float]] = [[0.0] * dim for _ in range(len(self.e_list))]
                coh_py: list[float] = [1.0] * len(self.e_list)
                for eid, e in enumerate(self.e_list):
                    t_idxs = self.e_sorted_turns[e]
                    if not t_idxs:
                        continue
                    c_vec_py = _py_mean_vec([unit_vecs_py[ti] for ti in t_idxs], dim)
                    c_norm = _py_norm(c_vec_py)
                    if c_norm > 1e-7 and math.isfinite(c_norm):
                        c_unit = [x / c_norm for x in c_vec_py]
                        centroids_py[eid] = c_unit
                        mean_sim = sum(_py_dot(unit_vecs_py[ti], c_unit) for ti in t_idxs) / len(t_idxs)
                        if math.isfinite(mean_sim):
                            coh_py[eid] = float(max(0.05, min(1.0, mean_sim)))
                self._centroids = centroids_py
                self._coherence = coh_py
                self.has_centroids = True

    def _ensure_centroids(self) -> None:
        with self._centroid_lock:
            if self._centroid_inputs is None:
                return
            clean_vecs, groups = self._centroid_inputs
            centroids = np.zeros((len(groups), clean_vecs.shape[1]), dtype=np.float64)
            coh = np.ones(len(groups), dtype=np.float64)
            norms = np.linalg.norm(clean_vecs, axis=1, keepdims=True)
            safe_norms = np.where(norms > 1e-9, norms, 1.0)
            unit_vecs = (clean_vecs / safe_norms).astype(np.float64, copy=False)
            for eid, indices in enumerate(groups):
                sub = unit_vecs[list(indices)]
                c_vec = sub.mean(axis=0)
                c_norm = float(np.linalg.norm(c_vec))
                if c_norm > 1e-7 and math.isfinite(c_norm):
                    c_vec = c_vec / c_norm
                    centroids[eid] = c_vec
                    sims = sub @ c_vec
                    mean_sim = float(np.mean(sims))
                    if math.isfinite(mean_sim):
                        coh[eid] = float(max(0.05, min(1.0, mean_sim)))
            self._centroids = centroids
            self._coherence = coh
            self._centroid_inputs = None

    @property
    def e_centroids(self) -> Any:
        """The optional gate's per-entity centroids for this verified snapshot."""
        self._ensure_centroids()
        return self._centroids

    @property
    def e_coherence(self) -> Any:
        """The optional gate's coherence scores, published with the centroids."""
        self._ensure_centroids()
        return self._coherence

    def _passage_norm(self, p_idx: int, use_sym_norm: bool) -> float:
        if not use_sym_norm:
            return 1.0
        v = float(self.p_deg_inv_beta[p_idx])
        return v if v > 0.0 else 1.0

    def _disambig_gate(
        self,
        bridge_ents: list[tuple[str, float]],
        q_vec: Any,
        *,
        use_coherence_gate: bool,
        coh_lambda: float = 0.5,
        q_align_lambda: float = 0.5,
    ) -> list[tuple[str, float]]:
        if not use_coherence_gate or not bridge_ents:
            return bridge_ents

        eids = [self.e_to_id[e] for e, _ in bridge_ents]
        if _HAS_NUMPY and isinstance(self.e_coherence, np.ndarray):
            coh_vals: Any = self.e_coherence[eids].astype(np.float64)
            if self.has_centroids and self.e_centroids is not None and q_vec is not None:
                q_arr = _sanitize_vec_1d(q_vec, self.e_centroids.shape[1])
                q_norm = float(np.linalg.norm(q_arr))
                if q_norm > 1e-9:
                    q_unit = q_arr / q_norm
                    q_sims: Any = (self.e_centroids[eids] @ q_unit).astype(np.float64)
                    q_sims = np.where(np.isfinite(q_sims), np.clip(q_sims, 0.1, 1.0), 1.0)
                else:
                    q_sims = np.ones(len(eids), dtype=np.float64)
            else:
                q_sims = np.ones(len(eids), dtype=np.float64)
        else:
            coh_vals = [float(self.e_coherence[ei]) for ei in eids]
            if self.has_centroids and self.e_centroids is not None and q_vec is not None:
                dim_c = len(self.e_centroids[0]) if self.e_centroids else 1
                q_arr_py = _sanitize_vec_1d(q_vec, dim_c)
                q_norm = _py_norm(q_arr_py)
                if q_norm > 1e-9:
                    q_unit_py = [x / q_norm for x in q_arr_py]
                    q_sims = [
                        max(0.1, min(1.0, s)) if math.isfinite(s) else 1.0
                        for s in (_py_dot(self.e_centroids[ei], q_unit_py) for ei in eids)
                    ]
                else:
                    q_sims = [1.0] * len(eids)
            else:
                q_sims = [1.0] * len(eids)

        gated: list[tuple[str, float]] = []
        for idx_i, (e, ea) in enumerate(bridge_ents):
            c_v = float(coh_vals[idx_i]) if math.isfinite(float(coh_vals[idx_i])) else 1.0
            q_v = float(q_sims[idx_i])
            g = (max(0.05, c_v) ** coh_lambda) * (max(0.1, q_v) ** q_align_lambda)
            gated.append((e, ea * g))
        gated.sort(key=lambda kv: kv[1], reverse=True)
        return gated

    def expand(
        self,
        query: Any,
        elig_set: set[int],
        seed_indices: list[int],
        seed_scores: list[float],
        turn_vecs: Any = None,
        q_vec: Any = None,
        *,
        top_bridge_entities: int = 48,
        max_candidates: int = 16,
        exclude_indices: set[int] | None = None,
        use_sym_norm: bool = True,
        ppr_steps: int = 2,
        ppr_alpha: float = 0.25,
        use_coherence_gate: bool = False,
        coh_lambda: float = 0.5,
        q_align_lambda: float = 0.5,
    ) -> tuple[list[int], dict[int, float], dict[int, int], dict[int, set[str]]]:
        """Run 2-hop bipartite entity-passage PPR expansion from `seed_indices`."""
        if not seed_indices or not self.e2p or max_candidates <= 0:
            return [], {}, {}, {}

        q_toks, seed_set = set(tokenize_lexical(query)), set(seed_indices)
        clean_seed_scores = [_safe_float(s, 0.0) for s in seed_scores]
        s_max, s_min = (max(clean_seed_scores), min(clean_seed_scores)) if clean_seed_scores else (1.0, 0.0)
        denom = (s_max - s_min) if (s_max - s_min) > 1e-9 else 1.0

        p0 = {
            p_idx: (0.4 + 0.6 * ((sc - s_min) / denom)) / (1.0 + 0.25 * rank_i)
            for rank_i, (p_idx, sc) in enumerate(zip(seed_indices, clean_seed_scores, strict=True))
        }
        p0_sum = sum(p0.values())
        if p0_sum <= 1e-12:
            return [], {}, {}, {}
        p0_norm = {k: v / p0_sum for k, v in p0.items()}

        def _one_bipartite_step(
            p_dist: dict[int, float],
            *,
            allow_seed_targets: bool,
            apply_novelty: bool,
        ) -> tuple[dict[int, float], dict[int, set[str]]]:
            e_act: dict[str, float] = defaultdict(float)
            e_src_sessions: dict[str, set[str]] = defaultdict(set)

            for p_idx, p_val in p_dist.items():
                if p_val <= 0.0:
                    continue
                p_norm = self._passage_norm(p_idx, use_sym_norm)
                p_sess = self.turn_sessions[p_idx]
                base_w = p_val * p_norm
                for e, ew in self.p2e[p_idx]:
                    nov = (1.15 if e not in q_toks else 0.95) if apply_novelty else 1.0
                    e_act[e] += base_w * ew * self.e_deg_penalty[e] * nov
                    e_src_sessions[e].add(p_sess)

            if not e_act:
                return {}, {}

            top_ents = sorted(e_act.items(), key=lambda kv: kv[1], reverse=True)[:top_bridge_entities]
            top_ents = self._disambig_gate(
                top_ents,
                q_vec,
                use_coherence_gate=use_coherence_gate,
                coh_lambda=coh_lambda,
                q_align_lambda=q_align_lambda,
            )

            next_p: dict[int, float] = defaultdict(float)
            b_ents_doc: dict[int, set[str]] = defaultdict(set)
            for e, ea in top_ents:
                if ea <= 0.0:
                    continue
                src_sess_set = e_src_sessions[e]
                for p_idx, ew in self.e2p[e]:
                    if p_idx not in elig_set:
                        continue
                    if (not allow_seed_targets) and (p_idx in seed_set):
                        continue
                    p_sess = self.turn_sessions[p_idx]
                    cross_mult = 1.0 if (p_sess not in src_sess_set) else 0.45
                    p_norm_out = self._passage_norm(p_idx, use_sym_norm)
                    next_p[p_idx] += ea * ew * cross_mult * p_norm_out
                    b_ents_doc[p_idx].add(e)
            return dict(next_p), dict(b_ents_doc)

        hop1_raw, bridge_ents_per_doc = _one_bipartite_step(
            p0_norm,
            allow_seed_targets=(ppr_steps >= 2),
            apply_novelty=True,
        )
        if not hop1_raw:
            return [], {}, {}, {}

        if ppr_steps >= 2:
            h1_sum = sum(hop1_raw.values())
            p1: dict[int, float] = {}
            if h1_sum > 1e-12:
                top_h1 = sorted(hop1_raw.items(), key=lambda kv: kv[1], reverse=True)[:32]
                top_h1_sum = sum(v for _, v in top_h1) or 1.0
                for k, v in p0_norm.items():
                    p1[k] = ppr_alpha * v
                for k, v in top_h1:
                    p1[k] = p1.get(k, 0.0) + (1.0 - ppr_alpha) * (v / top_h1_sum)
            else:
                p1 = dict(p0_norm)

            hop2_raw, b_ents_hop2 = _one_bipartite_step(
                p1,
                allow_seed_targets=False,
                apply_novelty=False,
            )

            h1_ns = {k: v for k, v in hop1_raw.items() if k not in seed_set}
            h1_max = max(h1_ns.values()) if h1_ns else 1.0
            h2_max = max(hop2_raw.values()) if hop2_raw else 1.0

            raw_act: dict[int, float] = {}
            all_keys = set(h1_ns.keys()) | set(hop2_raw.keys())
            for k in all_keys:
                v1 = (h1_ns.get(k, 0.0) / h1_max) if h1_max > 1e-12 else 0.0
                v2 = (hop2_raw.get(k, 0.0) / h2_max) if h2_max > 1e-12 else 0.0
                raw_act[k] = (1.0 - ppr_alpha) * v2 + ppr_alpha * v1
                if k in b_ents_hop2:
                    bridge_ents_per_doc.setdefault(k, set()).update(b_ents_hop2[k])
            for s in seed_set:
                bridge_ents_per_doc.pop(s, None)
        else:
            raw_act = hop1_raw

        bridge_cnt_map = {idx: len(es) for idx, es in bridge_ents_per_doc.items()}

        max_act = max(raw_act.values()) if raw_act else 0.0
        norm_graph_act: dict[int, float] = {idx: v / max_act for idx, v in raw_act.items()} if max_act > 1e-12 else {}

        combined_act: dict[int, float] = dict(norm_graph_act)
        if turn_vecs is not None and len(turn_vecs) == self.n_docs and self.n_docs > 0 and len(seed_indices) > 0:
            rank_w_list = [1.0 / (1.0 + 0.22 * r) for r in range(len(seed_indices))]
            if _HAS_NUMPY and isinstance(turn_vecs, np.ndarray):
                seed_vecs = turn_vecs[seed_indices]
                sim_mat = (turn_vecs @ seed_vecs.T).astype(np.float64)
                rank_w = np.array(rank_w_list, dtype=np.float64)
                weighted_sim = sim_mat * rank_w[None, :]
                seed_best: Any = np.nan_to_num(weighted_sim.max(axis=1), nan=0.0, posinf=0.0, neginf=0.0)
                cand_universe = set(norm_graph_act.keys())
                if len(elig_set) > 0:
                    k_sem = min(60, self.n_docs)
                    if k_sem >= self.n_docs:
                        top_sem = list(range(self.n_docs))
                    else:
                        cutoff_sem = float(np.partition(seed_best, -k_sem)[-k_sem])
                        cand_sem = np.flatnonzero(seed_best >= cutoff_sem).tolist()
                        cand_sem.sort(key=lambda di: (-float(seed_best[di]), di))
                        top_sem = cand_sem[:k_sem]
                    for ii in top_sem:
                        if ii in elig_set and ii not in seed_set:
                            cand_universe.add(ii)
            else:
                seed_vecs_py = [turn_vecs[si] for si in seed_indices]
                seed_best = [0.0] * self.n_docs
                for di in range(self.n_docs):
                    dv = turn_vecs[di]
                    best_v = -1e30
                    for r_i, sv in enumerate(seed_vecs_py):
                        val_s = _py_dot(dv, sv) * rank_w_list[r_i]
                        if math.isfinite(val_s) and val_s > best_v:
                            best_v = val_s
                    seed_best[di] = best_v if best_v > -1e29 else 0.0
                cand_universe = set(norm_graph_act.keys())
                if len(elig_set) > 0:
                    k_sem = min(60, self.n_docs)
                    top_sem = sorted(range(self.n_docs), key=lambda di: (-seed_best[di], di))[:k_sem]
                    for ii in top_sem:
                        if ii in elig_set and ii not in seed_set:
                            cand_universe.add(ii)

            seed_sess_top = {self.turn_sessions[s] for s in seed_indices[:4]}
            for idx in cand_universe:
                g_val = norm_graph_act.get(idx, 0.0)
                s_val = max(0.0, _safe_float(seed_best[idx], 0.0))
                val = (0.45 * g_val + 0.55 * s_val) * (1.08 if self.turn_sessions[idx] not in seed_sess_top else 0.96)
                if val > 0.0:
                    combined_act[idx] = val

        # [A17] Strictly require positive activation (> 0.0) so zero-activation candidates are NEVER admitted
        pos_act = {idx: v for idx, v in combined_act.items() if v > 0.0}
        if not pos_act:
            return [], {}, {}, bridge_ents_per_doc

        max_c = max(pos_act.values())
        if max_c > 1e-12:
            norm_act_map = {idx: v / max_c for idx, v in pos_act.items()}
        else:
            norm_act_map = pos_act

        excl = exclude_indices or set()
        ranked = sorted(
            (idx for idx in norm_act_map if idx not in excl),
            key=lambda idx: (norm_act_map[idx], bridge_cnt_map.get(idx, 0)),
            reverse=True,
        )
        return ranked[:max_candidates], norm_act_map, bridge_cnt_map, bridge_ents_per_doc

    def compute_entity_temporal_features(
        self,
        query: Any,
        pool_indices: list[int],
        elig_indices: list[int],
        top1_seed_idx: int | None,
        bridge_ents_per_doc: dict[int, set[str]],
    ) -> tuple[dict[int, float], dict[int, float], dict[int, float]]:
        """Compute entity span, latest-occurrence, and temporal-contrast features."""
        if not pool_indices or not elig_indices:
            return {}, {}, {}

        n_elig = len(elig_indices)
        denom_pos = float(max(n_elig - 1, 1))
        pos_in_elig = {idx: pos for pos, idx in enumerate(elig_indices)}
        elig_set = set(elig_indices)

        seed_rel_pos = (
            (pos_in_elig[top1_seed_idx] / denom_pos)
            if (top1_seed_idx is not None and top1_seed_idx in pos_in_elig)
            else 0.5
        )

        q_ents = _extract_query_entities(query) & self.e2p.keys()
        ent_stats_cache: dict[str, tuple[float, int, int]] = {}

        def _get_ent_elig_stats(e: str) -> tuple[float, int, int]:
            st = ent_stats_cache.get(e)
            if st is not None:
                return st
            elig_occ = [t_i for t_i in self.e_sorted_turns.get(e, ()) if t_i in elig_set]
            cnt = len(elig_occ)
            if cnt == 0:
                res = (0.0, -1, 0)
            elif cnt == 1:
                res = (0.0, elig_occ[0], 1)
            else:
                p_min = pos_in_elig[elig_occ[0]]
                p_max = pos_in_elig[elig_occ[-1]]
                span = max(0.0, min(1.0, (p_max - p_min) / denom_pos))
                res = (span, elig_occ[-1], cnt)
            ent_stats_cache[e] = res
            return res

        span_map: dict[int, float] = {}
        latest_map: dict[int, float] = {}
        contrast_map: dict[int, float] = {}

        for idx in pool_indices:
            cand_rel_pos = pos_in_elig.get(idx, 0) / denom_pos
            contrast_map[idx] = abs(cand_rel_pos - seed_rel_pos)

            rel_ents: set[str] = set()
            if q_ents:
                rel_ents |= self.p_ent_set[idx] & q_ents
            b_es = bridge_ents_per_doc.get(idx)
            if b_es:
                rel_ents |= b_es

            if not rel_ents:
                span_map[idx] = 0.0
                latest_map[idx] = 0.0
                continue

            max_span = 0.0
            is_latest = 0.0
            for e in rel_ents:
                span, latest_idx, cnt = _get_ent_elig_stats(e)
                max_span = max(max_span, span)
                if cnt >= 2 and latest_idx == idx:
                    is_latest = 1.0
            span_map[idx] = max_span
            latest_map[idx] = is_latest

        return span_map, latest_map, contrast_map


# ---------------------------------------------------------------------------
# Track 3: Deterministic Temporal Anchor Track (Built strictly on visible turns)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=16384)
def _document_anchors(text, day):
    """A one-file edit changes corpus statistics, not other documents' literal time anchors."""
    result = extract_temporal_anchors(text, day)
    return (
        tuple(result["intervals"]), frozenset(result["months"]),
        frozenset(result["years"]), frozenset(result["weekdays"]),
    )


class TemporalAnchorTrackClean:
    """Deterministic temporal index + soft proximity kernel + timeline stratification."""

    def __init__(self, turns: Sequence[dict[str, Any]], turn_sessions: Sequence[str]) -> None:
        self.n_docs = len(turns)
        self.turn_sessions = list(turn_sessions)

        self.utt_ord: list[int | None] = []
        self.utt_year: list[int | None] = []
        self.utt_month: list[int | None] = []
        self.utt_weekday: list[int | None] = []
        self.mentioned_intervals: list[list[tuple[int, int, int]]] = []
        self.mentioned_months: list[set[int]] = []
        self.mentioned_years: list[set[int]] = []
        self.mentioned_weekdays: list[set[int]] = []
        self.has_explicit_anchor: Any = np.zeros(self.n_docs, dtype=np.float64) if _HAS_NUMPY else [0.0] * self.n_docs

        self.session_to_indices: dict[str, list[int]] = defaultdict(list)
        sess_min_ord: dict[str, int] = {}

        for idx, t in enumerate(turns):
            d_obj = _parse_utc_date(t.get("spoken_at") or t.get("time") or t.get("date"))
            ord_v = _date_to_ordinal(d_obj)
            self.utt_ord.append(ord_v)
            self.utt_year.append(d_obj.year if d_obj else None)
            self.utt_month.append(d_obj.month if d_obj else None)
            self.utt_weekday.append(d_obj.weekday() if d_obj else None)

            text = f"{_safe_str(t.get('user'))}\n{_safe_str(t.get('assistant'))[:800]}"
            intervals, months, years, weekdays = _document_anchors(text, d_obj)
            self.mentioned_intervals.append(list(intervals))
            self.mentioned_months.append(set(months))
            self.mentioned_years.append(set(years))
            self.mentioned_weekdays.append(set(weekdays))
            if intervals or months or years or weekdays:
                self.has_explicit_anchor[idx] = 1.0

            sess = self.turn_sessions[idx]
            self.session_to_indices[sess].append(idx)
            if ord_v is not None:
                if sess not in sess_min_ord or ord_v < sess_min_ord[sess]:
                    sess_min_ord[sess] = ord_v

        self.chrono_sessions: list[str] = sorted(
            self.session_to_indices.keys(),
            key=lambda s: (sess_min_ord.get(s, 10**9), s),
        )

    @staticmethod
    def _interval_dist(a1: int, a2: int, b1: int, b2: int) -> int:
        if a2 < b1:
            return b1 - a2
        if b2 < a1:
            return a1 - b2
        return 0

    def retrieve(
        self,
        query: Any,
        now_str: Any,
        elig_indices: list[int],
        base_rel_scores: Any,
        *,
        max_candidates: int = 16,
        exclude_indices: set[int] | None = None,
    ) -> tuple[list[int], dict[int, float], bool, set[int]]:
        """Retrieve temporal candidates and also return independent temporal hit set (A17)."""
        q_str = _safe_str(query)
        if not q_str.strip() or not elig_indices or max_candidates <= 0:
            return [], {}, False, set()

        has_temp_cue = has_temporal_cue(q_str)
        is_ordering = has_ordering_cue(q_str)
        now_date = _parse_utc_date(now_str)
        q_anc = extract_temporal_anchors(q_str, now_date, respect_negation=True)
        has_explicit_q_time = bool(q_anc["intervals"] or q_anc["months"] or q_anc["years"] or q_anc["weekdays"])

        # Explicit negation of temporal/ordering intent without explicit date anchors -> do not trigger (A09)
        if not has_temp_cue and not is_ordering and not has_explicit_q_time:
            return [], {}, False, set()

        elig_set = set(elig_indices)
        excl = exclude_indices or set()
        temp_score_map: dict[int, float] = {}

        if _HAS_NUMPY and isinstance(base_rel_scores, np.ndarray):
            b_vals = base_rel_scores[elig_indices]
            b_min, b_max = float(b_vals.min()), float(b_vals.max())
        else:
            b_vals = [float(base_rel_scores[i]) for i in elig_indices]
            b_min, b_max = min(b_vals), max(b_vals)
        b_span = (b_max - b_min) if (b_max - b_min) > 1e-9 else 1.0

        if has_explicit_q_time:
            q_ints = q_anc["intervals"]
            q_mos = q_anc["months"]
            q_yrs = q_anc["years"]
            q_wds = q_anc["weekdays"]

            for idx in elig_indices:
                best_k = 0.0
                u_o = self.utt_ord[idx]
                if q_ints:
                    for qs, qe, qtau in q_ints:
                        if u_o is not None:
                            d_u = self._interval_dist(qs, qe, u_o, u_o)
                            best_k = max(best_k, math.exp(-d_u / float(qtau)))
                        for ds, de, dtau in self.mentioned_intervals[idx]:
                            d_m = self._interval_dist(qs, qe, ds, de)
                            tau = float(max(qtau, dtau))
                            best_k = max(best_k, math.exp(-d_m / tau))

                sym_bonus = 0.0
                if q_mos:
                    if (self.utt_month[idx] in q_mos) or bool(self.mentioned_months[idx] & q_mos):
                        sym_bonus += 0.55
                if q_yrs:
                    if (self.utt_year[idx] in q_yrs) or bool(self.mentioned_years[idx] & q_yrs):
                        sym_bonus += 0.30
                if q_wds:
                    if (self.utt_weekday[idx] in q_wds) or bool(self.mentioned_weekdays[idx] & q_wds):
                        sym_bonus += 0.35
                k_val = max(best_k, min(1.0, sym_bonus))
                if k_val > 0.01:
                    temp_score_map[idx] = k_val

        # [A17] Build independent ranked list & freeze `indep_hits` STRICTLY BEFORE `exclude_indices`
        indep_ranked: list[int] = []
        indep_seen: set[int] = set()

        if has_explicit_q_time and temp_score_map:
            scored_all = sorted(
                temp_score_map.keys(),
                key=lambda idx: 0.50 * temp_score_map[idx] + 0.50 * ((float(base_rel_scores[idx]) - b_min) / b_span),
                reverse=True,
            )
            for idx in scored_all:
                if idx not in indep_seen:
                    indep_ranked.append(idx)
                    indep_seen.add(idx)

        timeline_ordered: list[int] = []
        if is_ordering or has_temp_cue:
            active_sessions = [
                (s, [i for i in self.session_to_indices[s] if i in elig_set]) for s in self.chrono_sessions
            ]
            active_sessions = [(s, idxs) for s, idxs in active_sessions if idxs]
            if active_sessions:
                per_sess_full: list[list[int]] = []
                for _s, idxs in active_sessions:
                    r_all = sorted(
                        idxs,
                        key=lambda i: ((float(base_rel_scores[i]) - b_min) / b_span)
                        + 0.06 * float(self.has_explicit_anchor[i]),
                        reverse=True,
                    )
                    if r_all:
                        per_sess_full.append(r_all)

                # Round-robin across chronological sessions (completely independent of exclude_indices)
                max_depth = max((len(b) for b in per_sess_full), default=0)
                for depth in range(max_depth):
                    for bucket in per_sess_full:
                        if depth < len(bucket):
                            cand = bucket[depth]
                            timeline_ordered.append(cand)
                            if cand not in indep_seen:
                                indep_ranked.append(cand)
                                indep_seen.add(cand)

        # Freeze independent hit set BEFORE applying exclude_indices (100% invariant to excl)
        indep_cap = max(max_candidates * 4, len(temp_score_map), 48)
        indep_hits: set[int] = set(temp_score_map.keys()) | set(indep_ranked[:indep_cap])

        # Select admitted candidates strictly from `indep_hits - excl`
        selected: list[int] = []
        selected_set: set[int] = set()
        if has_explicit_q_time and temp_score_map:
            quota_a = max_candidates if not is_ordering else max_candidates // 2
            for idx in indep_ranked:
                if idx in temp_score_map and idx not in excl and idx not in selected_set:
                    selected.append(idx)
                    selected_set.add(idx)
                    if len(selected) >= quota_a:
                        break

        if len(selected) < max_candidates and timeline_ordered:
            for cand in timeline_ordered:
                if cand in indep_hits and cand not in excl and cand not in selected_set:
                    selected.append(cand)
                    selected_set.add(cand)
                    if cand not in temp_score_map:
                        temp_score_map[cand] = 0.5 + 0.3 * float(self.has_explicit_anchor[cand])
                    if len(selected) >= max_candidates:
                        break

        return selected[:max_candidates], temp_score_map, True, indep_hits


# ---------------------------------------------------------------------------
# Track 4: Session-Level Coarse-Grained Coverage (Built strictly on visible turns)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Track 4: Session Broad Coverage (Dual-Mode NumPy / Pure Python)
# ---------------------------------------------------------------------------


class SessionBroadTrackClean:
    """Session-level coarse-grained coverage track built strictly on visible turns."""

    def __init__(
        self,
        turns: Sequence[Mapping[str, Any]],
        turn_vecs: Any,
        turn_sessions: Sequence[str],
    ) -> None:
        self.n_docs = len(turns)
        self.turn_sessions = list(turn_sessions)

        sess_to_indices: dict[str, list[int]] = defaultdict(list)
        for idx, sess in enumerate(self.turn_sessions):
            sess_to_indices[sess].append(idx)

        self.sessions: list[str] = list(sess_to_indices.keys())
        self.sess_to_id: dict[str, int] = {s: i for i, s in enumerate(self.sessions)}
        self.sess_indices: list[list[int]] = [sess_to_indices[s] for s in self.sessions]
        self.n_sessions = len(self.sessions)

        clean_vecs = _sanitize_vec_2d(turn_vecs, self.n_docs)
        dim = _vec_dim(clean_vecs)
        if _HAS_NUMPY and isinstance(clean_vecs, np.ndarray):
            sess_vecs: Any = np.zeros((self.n_sessions, dim), dtype=np.float64)
            for s_id, idxs in enumerate(self.sess_indices):
                mean_v = clean_vecs[idxs].mean(axis=0).astype(np.float64)
                norm = float(np.linalg.norm(mean_v))
                if norm > 1e-9 and math.isfinite(norm):
                    mean_v /= norm
                else:
                    mean_v = np.zeros(dim, dtype=np.float64)
                sess_vecs[s_id] = mean_v
            self.sess_vecs = sess_vecs
        else:
            sess_vecs_py: list[list[float]] = []
            for idxs in self.sess_indices:
                mv = _py_mean_vec([clean_vecs[i] for i in idxs], dim)
                sess_vecs_py.append(_py_unit_vec(mv))
            self.sess_vecs = sess_vecs_py

        self.sess_lens = [0.0] * self.n_sessions
        self.sess_postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for s_id, idxs in enumerate(self.sess_indices):
            parts: list[str] = []
            for idx in idxs:
                t = turns[idx]
                parts.append(_safe_str(t.get("user")))
                parts.append(_safe_str(t.get("assistant"))[:300])
            toks = tokenize_lexical("\n".join(parts))
            self.sess_lens[s_id] = float(len(toks))
            tf = Counter(toks)
            for term, f in tf.items():
                self.sess_postings[term].append((s_id, f))

        self.avg_slen = max((sum(self.sess_lens) / self.n_sessions) if self.n_sessions > 0 else 1.0, 1.0)
        self.sess_idfs = {
            term: math.log((self.n_sessions - len(pl) + 0.5) / (len(pl) + 0.5) + 1.0)
            for term, pl in self.sess_postings.items()
        }

    def _score_session_bm25(self, query: Any) -> list[float]:
        scores = [0.0] * self.n_sessions
        q_toks = tokenize_lexical(query)
        if not q_toks or self.n_sessions == 0:
            return scores
        q_tf = Counter(q_toks)
        k1, b, avgdl = 1.2, 0.75, self.avg_slen
        for term, qw in q_tf.items():
            pl = self.sess_postings.get(term)
            if not pl:
                continue
            idf = self.sess_idfs[term]
            for s_id, f in pl:
                dl = self.sess_lens[s_id]
                scores[s_id] += qw * idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))
        return scores

    def retrieve(
        self,
        query: Any,
        q_vec: Any,
        elig_indices: list[int],
        stage1_top_indices: list[int],
        base_rel_scores: Any,
        *,
        max_candidates: int = 16,
        entropy_threshold: float = 0.88,
        exclude_indices: set[int] | None = None,
    ) -> tuple[list[int], dict[int, float], bool, float, set[int]]:
        """Retrieve session-broad summary candidates and independent session hit set."""
        if self.n_sessions == 0 or not elig_indices:
            return [], {}, False, 0.0, set()

        elig_set = set(elig_indices)
        excl = exclude_indices or set()

        dim = _vec_dim(self.sess_vecs)
        q_clean = _sanitize_vec_1d(q_vec, dim)
        if _HAS_NUMPY and isinstance(self.sess_vecs, np.ndarray):
            s_dense = np.nan_to_num(
                (self.sess_vecs @ q_clean).astype(np.float64),
                nan=0.0,
                posinf=0.0,
                neginf=0.0,
            ).tolist()
        else:
            s_dense = [v if math.isfinite(v) else 0.0 for v in (_py_dot(sv, q_clean) for sv in self.sess_vecs)]
        s_bm25 = self._score_session_bm25(query)

        active_sess_ids: list[int] = []
        sess_elig_map: dict[int, list[int]] = {}
        s_max_turn = [-1e9] * self.n_sessions
        for s_id, idxs in enumerate(self.sess_indices):
            e_idxs = [i for i in idxs if i in elig_set]
            if e_idxs:
                sess_elig_map[s_id] = e_idxs
                active_sess_ids.append(s_id)
                if _HAS_NUMPY and isinstance(base_rel_scores, np.ndarray):
                    s_max_turn[s_id] = float(base_rel_scores[e_idxs].max())
                else:
                    s_max_turn[s_id] = max(float(base_rel_scores[i]) for i in e_idxs)

        if not active_sess_ids:
            return [], {}, False, 0.0, set()

        def _minmax_active(vals: list[float]) -> list[float]:
            sub = [vals[s] for s in active_sess_ids]
            lo, hi = min(sub), max(sub)
            out = [0.0] * self.n_sessions
            if (hi - lo) > 1e-9:
                inv = 1.0 / (hi - lo)
                for s in active_sess_ids:
                    out[s] = (vals[s] - lo) * inv
            return out

        s_dense_n = _minmax_active(s_dense)
        s_bm25_n = _minmax_active(s_bm25)
        s_max_turn_n = _minmax_active(s_max_turn)

        sess_agg = [0.45 * s_dense_n[s] + 0.30 * s_bm25_n[s] + 0.25 * s_max_turn_n[s] for s in range(self.n_sessions)]

        sess_score_by_turn: dict[int, float] = {}
        for s_id, e_idxs in sess_elig_map.items():
            sc = sess_agg[s_id]
            for idx in e_idxs:
                sess_score_by_turn[idx] = sc

        q_str = _safe_str(query).strip()
        if not q_str or max_candidates <= 0:
            return [], sess_score_by_turn, False, 0.0, set()

        top30 = stage1_top_indices[:30]
        if top30 and len(active_sess_ids) > 1:
            cnts = Counter(self.turn_sessions[i] for i in top30)
            tot = float(len(top30))
            ent = -sum((c / tot) * math.log(c / tot) for c in cnts.values() if c > 0)
            max_ent = math.log(min(len(top30), len(active_sess_ids)))
            norm_entropy = ent / max_ent if max_ent > 1e-9 else 0.0
        else:
            norm_entropy = 0.0

        has_broad_cue = has_broad_summary_cue(q_str)
        if _has_explicit_negated_cue(q_str, BROAD_SUMMARY_RE):
            return [], sess_score_by_turn, False, norm_entropy, set()

        triggered = has_broad_cue or (norm_entropy >= entropy_threshold)
        if not triggered:
            return [], sess_score_by_turn, False, norm_entropy, set()

        ranked_sids = sorted(active_sess_ids, key=lambda s: sess_agg[s], reverse=True)
        top_k_sess = max(min(6, len(ranked_sids)), int(math.ceil(0.70 * len(ranked_sids))))
        selected_sids = ranked_sids[:top_k_sess]

        per_sess_full: list[list[int]] = []
        for s_id in selected_sids:
            all_sorted = sorted(sess_elig_map[s_id], key=lambda i: float(base_rel_scores[i]), reverse=True)
            if all_sorted:
                per_sess_full.append(all_sorted)

        indep_ranked: list[int] = []
        indep_seen: set[int] = set()
        for depth in (0, 1, 2, 3, 4):
            for cands in per_sess_full:
                if depth < len(cands):
                    cand = cands[depth]
                    if cand not in indep_seen:
                        indep_ranked.append(cand)
                        indep_seen.add(cand)

        indep_hits: set[int] = set(indep_ranked)
        selected: list[int] = []
        for cand in indep_ranked:
            if cand not in excl:
                selected.append(cand)
                if len(selected) >= max_candidates:
                    break

        return selected[:max_candidates], sess_score_by_turn, True, norm_entropy, indep_hits


def _canonical_quotas_for_pool(max_pool: int) -> tuple[int, int, int]:
    """Single source of truth for canonical expansion quotas by `max_pool` (A13)."""
    if max_pool == 160:
        return 18, 20, 20
    if max_pool == 120:
        return 12, 14, 14
    if max_pool == 80:
        return 6, 8, 8
    scale = max(0.0, float(max_pool)) / 120.0
    return int(round(12 * scale)), int(round(14 * scale)), int(round(14 * scale))
