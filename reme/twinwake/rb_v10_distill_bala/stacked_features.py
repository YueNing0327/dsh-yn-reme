"""Stage-2 whole-block trajectory feature builder for Stacked Pure-CPU GBDT.

Zero corpus vocabulary, zero external dependencies, <0.2 ms/block pure Python.
Transforms Stage-1 sentence predictions `s1` + base structural signals into
paragraph-level context features (5-sentence window, sandwich detection,
section-lead propagation, anaphora/pivot interactions, within-block z/rank).
"""
from __future__ import annotations

import math
from typing import Sequence

from .features import CPU_FEATURE_NAMES

_F1_IDX = {name: i for i, name in enumerate(CPU_FEATURE_NAMES)}

STAGE2_FEATURE_NAMES: list[str] = [
    # 0..6: Stage-1 local window & anchors
    "s1",
    "prev1_s1",
    "prev2_s1",
    "next1_s1",
    "next2_s1",
    "lead_s1",
    "section_lead_s1",
    # 7..12: Block-level trajectory distribution & normalization
    "block_mean_s1",
    "block_std_s1",
    "block_max_s1",
    "s1_z",
    "s1_gap_to_max",
    "s1_rank_pct",
    # 13..17: Local paragraph coherence & sandwich signals
    "sandwich_min_s1",
    "window3_mean_s1",
    "window5_mean_s1",
    "s1_delta_from_prev",
    "s1_delta_from_next",
    # 18..21: Discourse / anaphora x Stage-1 interactions
    "anaphora_x_prev1_s1",
    "anaphora_x_lead_s1",
    "pivot_x_prev1_s1",
    "list_x_section_lead_s1",
    # 22..27: Direct structural anchors carried from Stage 1
    "rel_pos",
    "dist_from_ends",
    "is_boilerplate",
    "has_time_anchor",
    "has_number_or_unit",
    "log_words",
]


def _rank_percentiles(vals: Sequence[float]) -> list[float]:
    n = len(vals)
    if n <= 1:
        return [1.0] * n
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    for pos, idx in enumerate(order):
        ranks[idx] = pos / (n - 1)
    return ranks


def build_stage2_block_features(
    s1_scores: Sequence[float],
    stage1_feats: Sequence[Sequence[float]],
) -> list[list[float]]:
    """Build 28-dim Stage-2 trajectory feature vectors for one assistant block."""
    n = len(s1_scores)
    if n == 0:
        return []
    if len(stage1_feats) != n:
        raise ValueError(f"s1_scores len {n} != stage1_feats len {len(stage1_feats)}")

    s1 = [float(v) for v in s1_scores]
    b_mean = sum(s1) / n
    b_var = sum((v - b_mean) ** 2 for v in s1) / n
    b_std = math.sqrt(b_var)
    b_max = max(s1)
    lead_s1 = s1[0]
    ranks = _rank_percentiles(s1)

    i_anaph = _F1_IDX["is_anaphora"]
    i_turn = _F1_IDX["is_discourse_turn"]
    i_list = _F1_IDX["is_list_or_heading"]
    i_rel = _F1_IDX["rel_pos"]
    i_dist = _F1_IDX["dist_from_ends"]
    i_boil = _F1_IDX["is_boilerplate"]
    i_time = _F1_IDX["has_time_anchor"]
    i_num = _F1_IDX["has_number_or_unit"]
    i_lwords = _F1_IDX["log_words"]

    # Track running section-lead Stage-1 score
    sec_leads: list[float] = []
    cur_sec = lead_s1
    for i in range(n):
        if i == 0 or stage1_feats[i][i_list] > 0.5:
            cur_sec = s1[i]
        sec_leads.append(cur_sec)

    out: list[list[float]] = []
    for i in range(n):
        v = s1[i]
        p1 = s1[i - 1] if i >= 1 else v
        p2 = s1[i - 2] if i >= 2 else p1
        n1 = s1[i + 1] if i + 1 < n else v
        n2 = s1[i + 2] if i + 2 < n else n1

        s1_z = (v - b_mean) / b_std if b_std > 1e-8 else 0.0
        s1_gap = b_max - v
        sand_min = p1 if p1 < n1 else n1
        w3 = (p1 + v + n1) / 3.0
        w5 = (p2 + p1 + v + n1 + n2) / 5.0
        d_prev = v - p1
        d_next = v - n1

        f = stage1_feats[i]
        is_anaph = f[i_anaph]
        is_turn = f[i_turn]
        is_list = f[i_list]
        sec_l = sec_leads[i]

        out.append(
            [
                v,
                p1,
                p2,
                n1,
                n2,
                lead_s1,
                sec_l,
                b_mean,
                b_std,
                b_max,
                s1_z,
                s1_gap,
                ranks[i],
                sand_min,
                w3,
                w5,
                d_prev,
                d_next,
                is_anaph * p1,
                is_anaph * sec_l,
                is_turn * p1,
                is_list * sec_l,
                f[i_rel],
                f[i_dist],
                f[i_boil],
                f[i_time],
                f[i_num],
                f[i_lwords],
            ]
        )
    return out
