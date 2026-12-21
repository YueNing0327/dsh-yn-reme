"""5-Fold Domain GroupKFold two-stage stacked LightGBM distillation & JSON export CLI.

Trains the compact pure-CPU 2-stage stacked GBDT sentence pruner (`<= 50 KB` JSON)
directly reusing the exact runtime feature extractors (`features.py`,
`stacked_features.py`), Bala packer (`bala_packer.py`), and JSON exporter
(`json_tree.py`) from `reme.twinwake.rb_v10_distill_bala`.

Zero-leakage stacking protocol:
  - Outer K-Fold `GroupKFold` strictly grouped by `"domain"` (unseen domains per fold).
  - Inside each outer training fold, an inner `GroupKFold` produces strictly
    out-of-fold Stage-1 predictions (`s1`) to construct the 28-dim Stage-2
    whole-block trajectory features — Stage-2 never trains on in-fold Stage-1 scores.
  - The final exported Stage-2 model is likewise fitted on full outer-OOF Stage-1 scores.

Example:
  python -m reme.twinwake.rb_v10_distill_bala.training.train_stacked_pruner \\
      --input data/teacher_labels.jsonl \\
      --output-weights ./student_pruner_stacked_gbdt.json \\
      --output-summary ./eval_stacked_summary.json
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Sequence

if __package__ in (None, ""):
    _TWINWAKE_DIR = str(Path(__file__).resolve().parent.parent.parent)
    if _TWINWAKE_DIR not in sys.path:
        sys.path.insert(0, _TWINWAKE_DIR)
    from rb_v10_distill_bala.bala_packer import bala_pack  # type: ignore[import-not-found]
    from rb_v10_distill_bala.features import (  # type: ignore[import-not-found]
        CPU_FEATURE_NAMES,
        extract_block_features,
    )
    from rb_v10_distill_bala.json_tree import (  # type: ignore[import-not-found]
        PureJsonStackedGBDT,
        export_stacked_lightgbm_to_json,
    )
    from rb_v10_distill_bala.sentence_split import (  # type: ignore[import-not-found]
        SentenceSpan,
        count_tokens_approx,
    )
    from rb_v10_distill_bala.stacked_features import (  # type: ignore[import-not-found]
        STAGE2_FEATURE_NAMES,
        build_stage2_block_features,
    )
else:
    from ..bala_packer import bala_pack
    from ..features import CPU_FEATURE_NAMES, extract_block_features
    from ..json_tree import PureJsonStackedGBDT, export_stacked_lightgbm_to_json
    from ..sentence_split import SentenceSpan, count_tokens_approx
    from ..stacked_features import STAGE2_FEATURE_NAMES, build_stage2_block_features

_CPU_IDX = {name: i for i, name in enumerate(CPU_FEATURE_NAMES)}


def score_sentences_rule(
    question: str,
    sentences: Sequence[SentenceSpan] | Sequence[str],
    same_turn_user: str = "",
) -> list[float]:
    """Zero-parameter heuristic baseline scorer used for OOF comparison."""
    feats = extract_block_features(question, sentences, same_turn_user=same_turn_user)
    scores: list[float] = []
    for f in feats:
        s = (
            0.40 * f[_CPU_IDX["q_bm25_norm"]]
            + 0.20 * f[_CPU_IDX["q_cover"]]
            + 0.12 * f[_CPU_IDX["q_exact_num_overlap"]]
            + 0.10 * f[_CPU_IDX["u_cover"]]
            + 0.10 * f[_CPU_IDX["anaphora_x_prev"]]
            + 0.08 * f[_CPU_IDX["neighbor_max_q"]]
            + 0.06 * f[_CPU_IDX["has_time_anchor"]]
            + 0.05 * f[_CPU_IDX["has_number_or_unit"]]
            + 0.04 * f[_CPU_IDX["is_discourse_turn"]]
            + 0.05 * f[_CPU_IDX["is_first_sent"]]
            + 0.03 * f[_CPU_IDX["is_last_sent"]]
            - 0.18 * f[_CPU_IDX["is_boilerplate"]]
        )
        scores.append(max(0.0, min(1.0, s)))
    return scores


def _require_training_deps():
    try:
        import lightgbm as lgb
        import numpy as np
        from scipy.stats import spearmanr
        from sklearn.metrics import roc_auc_score
        from sklearn.model_selection import GroupKFold, KFold
    except ImportError as exc:
        raise RuntimeError(
            "Distillation training requires optional ML dependencies. Install them with:\n"
            "  pip install lightgbm numpy scipy scikit-learn"
        ) from exc
    return lgb, np, spearmanr, roc_auc_score, GroupKFold, KFold


def _blocks_to_row_indices(
    np: Any,
    block_slices: Sequence[tuple[int, int]],
    block_indices: Sequence[int],
):
    return np.concatenate([np.arange(block_slices[bi][0], block_slices[bi][1]) for bi in block_indices])


def _build_stage2_matrix(
    np: Any,
    s1_vec: Any,
    x_cpu_raw: Sequence[Sequence[float]],
    block_slices: Sequence[tuple[int, int]],
    block_indices: Sequence[int],
):
    rows: list[list[float]] = []
    for bi in block_indices:
        st, ed = block_slices[bi]
        rows.extend(build_stage2_block_features(s1_vec[st:ed].tolist(), x_cpu_raw[st:ed]))
    return np.asarray(rows, dtype=np.float64)


def _wb_auc_on_blocks(
    np: Any,
    roc_auc_score: Any,
    y_true: Any,
    y_pred: Any,
    block_slices: Sequence[tuple[int, int]],
    block_indices: Sequence[int],
) -> float:
    aucs: list[float] = []
    for bi in block_indices:
        st, ed = block_slices[bi]
        yt = y_true[st:ed]
        yp = y_pred[st:ed]
        if len(yt) < 4:
            continue
        q70 = float(np.quantile(yt, 0.70))
        yb = (yt >= q70).astype(int)
        if 0 < yb.sum() < len(yb):
            aucs.append(float(roc_auc_score(yb, yp)))
    return float(np.mean(aucs)) if aucs else 0.0


def _eval_subset(
    np: Any,
    spearmanr: Any,
    roc_auc_score: Any,
    name: str,
    y_true: Any,
    y_pred: Any,
    block_slices: Sequence[tuple[int, int]],
    samples: Sequence[dict[str, Any]],
    block_indices: Sequence[int],
    *,
    run_bala: bool = True,
) -> dict[str, Any]:
    sel_slices = [block_slices[bi] for bi in block_indices]
    sel_samples = [samples[bi] for bi in block_indices]

    flat_idx = np.concatenate([np.arange(st, ed) for st, ed in sel_slices])
    yt_all = y_true[flat_idx]
    yp_all = y_pred[flat_idx]

    aucs: dict[str, float | None] = {}
    for th in (0.1, 0.3, 0.5):
        yb = (yt_all >= th).astype(int)
        aucs[f"auc@{th}"] = (
            round(float(roc_auc_score(yb, yp_all)), 4)
            if 0 < yb.sum() < len(yb)
            else None
        )

    wb_aucs: list[float] = []
    block_rhos: list[float] = []
    top30_rec: list[float] = []
    top50_rec: list[float] = []

    for st, ed in sel_slices:
        yt = y_true[st:ed]
        yp = y_pred[st:ed]
        n = ed - st
        if n >= 4:
            q70 = float(np.quantile(yt, 0.70))
            yb = (yt >= q70).astype(int)
            if 0 < yb.sum() < n:
                wb_aucs.append(float(roc_auc_score(yb, yp)))
        if n >= 3 and np.std(yt) > 1e-8 and np.std(yp) > 1e-8:
            r = float(spearmanr(yt, yp).statistic)
            if not math.isnan(r):
                block_rhos.append(r)
        for frac, bucket in ((0.30, top30_rec), (0.50, top50_rec)):
            k = max(1, int(round(n * frac)))
            t_top = set(np.argsort(-yt)[:k].tolist())
            p_top = set(np.argsort(-yp)[:k].tolist())
            bucket.append(len(t_top & p_top) / k)

    res: dict[str, Any] = {
        "name": name,
        "num_blocks": len(sel_slices),
        **aucs,
        "within_block_auc_top30": round(float(np.mean(wb_aucs)), 4) if wb_aucs else 0.0,
        "spearman_per_block": round(float(np.mean(block_rhos)), 4) if block_rhos else 0.0,
        "top30_overlap": round(float(np.mean(top30_rec)), 4) if top30_rec else 0.0,
        "top50_overlap": round(float(np.mean(top50_rec)), 4) if top50_rec else 0.0,
    }

    if run_bala:
        mass_ratios: list[float] = []
        sent_jaccards: list[float] = []
        fidelity_ok_all = True
        for sample, (st, ed) in zip(sel_samples, sel_slices):
            spans = [
                SentenceSpan(idx=s["idx"], start=s["start"], end=s["end"], text=s["text"])
                for s in sample["sentences"]
            ]
            orig_toks = int(sample.get("orig_tokens") or count_tokens_approx(sample["assistant_text"]))
            budget = max(60, int(orig_toks * 0.50))
            t_scores = y_true[st:ed].tolist()
            p_scores = y_pred[st:ed].tolist()
            t_pack = bala_pack(sample["assistant_text"], t_scores, budget, spans=spans)
            p_pack = bala_pack(sample["assistant_text"], p_scores, budget, spans=spans)
            if not p_pack.fidelity_ok or p_pack.new_tokens > budget:
                fidelity_ok_all = False
            t_mass = sum(t_scores[i] for i in t_pack.kept_indices)
            p_mass = sum(t_scores[i] for i in p_pack.kept_indices)
            if t_mass > 1e-6:
                mass_ratios.append(min(1.0, p_mass / t_mass))
            t_set, p_set = set(t_pack.kept_indices), set(p_pack.kept_indices)
            if t_set or p_set:
                sent_jaccards.append(len(t_set & p_set) / len(t_set | p_set))
        res["bala50_teacher_mass_retention"] = (
            round(float(np.mean(mass_ratios)), 4) if mass_ratios else 0.0
        )
        res["bala50_sent_jaccard_vs_teacher"] = (
            round(float(np.mean(sent_jaccards)), 4) if sent_jaccards else 0.0
        )
        res["bala50_fidelity_and_budget_ok"] = fidelity_ok_all

    return res


def _make_splitter(GroupKFold: Any, KFold: Any, groups: Sequence[str], n_splits: int, seed: int):
    unique_groups = len(set(groups))
    if unique_groups >= 2:
        k = min(n_splits, unique_groups)
        return GroupKFold(n_splits=k), True, k
    k = min(n_splits, len(groups))
    if k < 2:
        raise ValueError("Need at least 2 samples to run cross-validation.")
    return KFold(n_splits=k, shuffle=True, random_state=seed), False, k


def train_and_export(
    input_paths: Sequence[str | Path],
    output_weights: str | Path,
    *,
    output_summary: str | Path | None = None,
    n_folds: int = 5,
    inner_folds: int = 4,
    stage1_trees: int = 95,
    stage1_leaves: int = 10,
    stage1_max_depth: int = 4,
    stage2_trees: int = 45,
    stage2_leaves: int = 7,
    stage2_max_depth: int = 3,
    min_child_samples: int = 400,
    round_digits: int = 7,
    seed: int = 42,
    n_jobs: int = 8,
    run_bala_eval: bool = True,
    teacher_name: str = "naver/xprovence-reranker-bgem3-v2",
) -> dict[str, Any]:
    """Train 2-stage stacked LightGBM pruner via Domain GroupKFold and export pure JSON."""
    lgb, np, spearmanr, roc_auc_score, GroupKFold, KFold = _require_training_deps()

    t_all = time.perf_counter()
    samples: list[dict[str, Any]] = []
    for p in input_paths:
        with Path(p).open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                samples.append(json.loads(line))

    if len(samples) < 2:
        raise ValueError(f"Expected at least 2 labeled samples, got {len(samples)}.")

    print(f"Loaded {len(samples)} teacher-labeled samples from {len(input_paths)} file(s)", flush=True)

    # Extract 33-dim pure-CPU features for all blocks
    t_f0 = time.perf_counter()
    x_cpu_list: list[list[float]] = []
    y_list: list[float] = []
    y_rel_list: list[float] = []
    rule_list: list[float] = []
    block_slices: list[tuple[int, int]] = []
    block_domains: list[str] = []

    for idx, s in enumerate(samples):
        sents = s.get("sentences") or []
        if not sents:
            continue
        spans = [
            SentenceSpan(idx=x["idx"], start=x["start"], end=x["end"], text=x["text"])
            for x in sents
        ]
        st = len(y_list)
        f_cpu = extract_block_features(
            s.get("question", ""), spans, same_turn_user=s.get("same_turn_user", "")
        )
        x_cpu_list.extend(f_cpu)
        rule_list.extend(
            score_sentences_rule(
                s.get("question", ""), spans, same_turn_user=s.get("same_turn_user", "")
            )
        )
        ps = [float(x["p_teacher"]) for x in sents]
        p_max = max(ps) if ps else 1.0
        p_min = min(ps) if ps else 0.0
        denom = max(p_max - p_min, 0.10)
        for p in ps:
            y_list.append(p)
            y_rel_list.append((p - p_min) / denom)
        block_slices.append((st, len(y_list)))
        block_domains.append(str(s.get("domain", f"sample_{idx}")))

    feat_sec = time.perf_counter() - t_f0
    n_blocks = len(block_slices)
    x_cpu = np.asarray(x_cpu_list, dtype=np.float64)
    y = np.asarray(y_list, dtype=np.float64)
    y_rel = np.asarray(y_rel_list, dtype=np.float64)
    rule_preds = np.asarray(rule_list, dtype=np.float64)

    # Zero out `log_block_sents` so Stage-1 cannot shortcut on block length
    block_len_idx = CPU_FEATURE_NAMES.index("log_block_sents")
    x_cpu_nolen = x_cpu.copy()
    x_cpu_nolen[:, block_len_idx] = 0.0

    # Auto-cap min_child_samples for small toy/custom datasets
    eff_min_child = min(min_child_samples, max(5, len(y) // 20))

    print(
        f"Matrix X_cpu={x_cpu.shape}, domains={len(set(block_domains))}, "
        f"feat={feat_sec * 1000 / max(1, n_blocks):.2f} ms/block, "
        f"min_child_samples={eff_min_child}",
        flush=True,
    )

    outer_splitter, used_group_outer, actual_outer_k = _make_splitter(
        GroupKFold, KFold, block_domains, n_folds, seed
    )
    outer_folds = (
        list(outer_splitter.split(np.arange(n_blocks), groups=block_domains))
        if used_group_outer
        else list(outer_splitter.split(np.arange(n_blocks)))
    )

    s1_params = dict(
        n_estimators=stage1_trees,
        max_depth=stage1_max_depth,
        num_leaves=stage1_leaves,
        min_child_samples=eff_min_child,
        learning_rate=0.06,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.75,
        reg_lambda=40.0,
        reg_alpha=5.0,
        min_split_gain=0.05,
        random_state=seed,
        n_jobs=n_jobs,
        verbose=-1,
    )
    s2_params = dict(
        n_estimators=stage2_trees,
        max_depth=stage2_max_depth,
        num_leaves=stage2_leaves,
        min_child_samples=eff_min_child,
        learning_rate=0.06,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.8,
        reg_lambda=40.0,
        reg_alpha=5.0,
        min_split_gain=0.05,
        random_state=seed,
        n_jobs=n_jobs,
        verbose=-1,
    )

    oof_s1 = np.zeros_like(y)
    oof_s2 = np.zeros_like(y)
    s1_tr_aucs: list[float] = []
    s1_va_aucs: list[float] = []
    s2_tr_aucs: list[float] = []
    s2_va_aucs: list[float] = []

    for fold_i, (tr_b_arr, va_b_arr) in enumerate(outer_folds):
        tr_b = tr_b_arr.tolist()
        va_b = va_b_arr.tolist()
        tr_rows = _blocks_to_row_indices(np, block_slices, tr_b)
        va_rows = _blocks_to_row_indices(np, block_slices, va_b)

        # Inner K-Fold OOF Stage-1 predictions for zero-leakage Stage-2 training
        tr_doms = [block_domains[bi] for bi in tr_b]
        inner_splitter, used_group_inner, _ = _make_splitter(
            GroupKFold, KFold, tr_doms, inner_folds, seed + fold_i + 1
        )
        inner_splits = (
            inner_splitter.split(np.arange(len(tr_b)), groups=tr_doms)
            if used_group_inner
            else inner_splitter.split(np.arange(len(tr_b)))
        )
        inner_oof_s1 = np.zeros_like(y)
        for in_tr_pos, in_va_pos in inner_splits:
            in_tr_b = [tr_b[p] for p in in_tr_pos]
            in_va_b = [tr_b[p] for p in in_va_pos]
            in_tr_rows = _blocks_to_row_indices(np, block_slices, in_tr_b)
            in_va_rows = _blocks_to_row_indices(np, block_slices, in_va_b)
            m_in = lgb.LGBMRegressor(**s1_params)
            m_in.fit(x_cpu_nolen[in_tr_rows], y_rel[in_tr_rows])
            inner_oof_s1[in_va_rows] = np.clip(m_in.predict(x_cpu_nolen[in_va_rows]), 0.0, 1.0)

        # Fit outer Stage-1 model on full tr_b
        m_s1 = lgb.LGBMRegressor(**s1_params)
        m_s1.fit(x_cpu_nolen[tr_rows], y_rel[tr_rows])
        p_s1_va = np.clip(m_s1.predict(x_cpu_nolen[va_rows]), 0.0, 1.0)
        p_s1_tr = np.clip(m_s1.predict(x_cpu_nolen[tr_rows]), 0.0, 1.0)
        oof_s1[va_rows] = p_s1_va

        full_s1_tr = np.zeros_like(y)
        full_s1_tr[tr_rows] = p_s1_tr
        full_s1_va = np.zeros_like(y)
        full_s1_va[va_rows] = p_s1_va
        s1_tr_aucs.append(_wb_auc_on_blocks(np, roc_auc_score, y, full_s1_tr, block_slices, tr_b))
        s1_va_aucs.append(_wb_auc_on_blocks(np, roc_auc_score, y, full_s1_va, block_slices, va_b))

        # Fit Stage-2 on strictly inner-OOF Stage-1 trajectory features
        x2_tr = _build_stage2_matrix(np, inner_oof_s1, x_cpu_list, block_slices, tr_b)
        x2_va = _build_stage2_matrix(np, full_s1_va, x_cpu_list, block_slices, va_b)
        m_s2 = lgb.LGBMRegressor(**s2_params)
        m_s2.fit(x2_tr, y_rel[tr_rows])
        p_s2_va = np.clip(m_s2.predict(x2_va), 0.0, 1.0)
        p_s2_tr = np.clip(m_s2.predict(x2_tr), 0.0, 1.0)
        oof_s2[va_rows] = p_s2_va

        full_s2_tr = np.zeros_like(y)
        full_s2_tr[tr_rows] = p_s2_tr
        full_s2_va = np.zeros_like(y)
        full_s2_va[va_rows] = p_s2_va
        s2_tr_aucs.append(_wb_auc_on_blocks(np, roc_auc_score, y, full_s2_tr, block_slices, tr_b))
        s2_va_aucs.append(_wb_auc_on_blocks(np, roc_auc_score, y, full_s2_va, block_slices, va_b))
        print(
            f"  Fold {fold_i + 1}/{actual_outer_k} done: "
            f"S1 wb_auc={s1_va_aucs[-1]:.4f}, S2 wb_auc={s2_va_aucs[-1]:.4f}",
            flush=True,
        )

    all_block_idxs = list(range(n_blocks))
    models_to_eval = [
        ("Rule_Baseline_ZeroParam", rule_preds, None, None),
        ("Stage1_SingleStage_GBDT", oof_s1, float(np.mean(s1_tr_aucs)), float(np.mean(s1_va_aucs))),
        ("Stage2_Stacked_GBDT", oof_s2, float(np.mean(s2_tr_aucs)), float(np.mean(s2_va_aucs))),
        ("Teacher_Oracle", y, None, None),
    ]

    oof_results: list[dict[str, Any]] = []
    for m_name, preds, tr_a, va_a in models_to_eval:
        res = _eval_subset(
            np,
            spearmanr,
            roc_auc_score,
            m_name,
            y,
            preds,
            block_slices,
            samples,
            all_block_idxs,
            run_bala=run_bala_eval,
        )
        if tr_a is not None and va_a is not None:
            res["train_wb_auc"] = round(tr_a, 4)
            res["oof_wb_auc_foldmean"] = round(va_a, 4)
            res["train_val_wb_auc_gap"] = round(tr_a - va_a, 4)
        oof_results.append(res)

    # Fit final full-data Stage-1 + Stage-2 (Stage-2 fitted on strictly outer-OOF oof_s1)
    final_s1 = lgb.LGBMRegressor(**s1_params)
    final_s1.fit(x_cpu_nolen, y_rel)

    x2_full_oof = _build_stage2_matrix(np, oof_s1, x_cpu_list, block_slices, all_block_idxs)
    final_s2 = lgb.LGBMRegressor(**s2_params)
    final_s2.fit(x2_full_oof, y_rel)

    out_json = Path(output_weights)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    metadata: dict[str, Any] = {
        "teacher": teacher_name,
        "target": "within_block_relative_p",
        "train_samples": n_blocks,
        "train_sentences": int(len(y)),
        "train_domains": len(set(block_domains)),
        "train_val_wb_auc_gap": oof_results[2].get("train_val_wb_auc_gap"),
    }
    if run_bala_eval:
        metadata["oof_bala50_retention"] = oof_results[2].get("bala50_teacher_mass_retention")

    export_stacked_lightgbm_to_json(
        final_s1.booster_,
        CPU_FEATURE_NAMES,
        final_s2.booster_,
        STAGE2_FEATURE_NAMES,
        out_json,
        stage1_link="clip01",
        stage2_link="clip01",
        metadata=metadata,
        round_digits=round_digits,
    )
    json_bytes = out_json.stat().st_size

    # Verify numerical alignment between PureJsonStackedGBDT and native LightGBM
    pure_stacked = PureJsonStackedGBDT.load(out_json)
    nat_s1 = np.clip(final_s1.predict(x_cpu_nolen), 0.0, 1.0)
    x2_nat = _build_stage2_matrix(np, nat_s1, x_cpu_list, block_slices, all_block_idxs)
    nat_s2 = np.clip(final_s2.predict(x2_nat), 0.0, 1.0)

    check_blocks = min(600, n_blocks)
    pure_s2_list: list[float] = []
    for bi in range(check_blocks):
        st, ed = block_slices[bi]
        p2, _ = pure_stacked.predict_block(x_cpu_list[st:ed])
        pure_s2_list.extend(p2)
    check_end = block_slices[check_blocks - 1][1]
    max_abs_diff = float(np.max(np.abs(nat_s2[:check_end] - np.asarray(pure_s2_list))))
    mean_abs_diff = float(np.mean(np.abs(nat_s2[:check_end] - np.asarray(pure_s2_list))))

    # Benchmark pure-CPU tree inference latency
    bench_blocks = min(400, n_blocks)
    t_tree0 = time.perf_counter()
    for bi in range(bench_blocks):
        st, ed = block_slices[bi]
        _ = pure_stacked.predict_block(x_cpu_list[st:ed])
    tree_ms = (time.perf_counter() - t_tree0) * 1000.0 / max(1, bench_blocks)

    s2_imps = final_s2.booster_.feature_importance(importance_type="gain")
    s2_top = sorted(
        [
            (STAGE2_FEATURE_NAMES[i], round(float(s2_imps[i]), 2))
            for i in range(len(STAGE2_FEATURE_NAMES))
            if s2_imps[i] > 0
        ],
        key=lambda kv: -kv[1],
    )[:12]

    summary = {
        "dataset": {
            "num_samples": n_blocks,
            "num_domains": len(set(block_domains)),
            "num_sentences": int(len(y)),
            "cv_scheme": (
                f"Outer {actual_outer_k}-Fold Domain GroupKFold + Inner {inner_folds}-Fold OOF Stacking"
                if used_group_outer
                else f"Outer {actual_outer_k}-Fold KFold + Inner {inner_folds}-Fold OOF Stacking"
            ),
        },
        "oof_evaluation": oof_results,
        "exported_stacked_student": {
            "path": str(out_json),
            "size_bytes": json_bytes,
            "size_kb": round(json_bytes / 1024.0, 2),
            "under_50kb": json_bytes <= 50 * 1024,
            "stage1_trees": stage1_trees,
            "stage2_trees": stage2_trees,
            "lgbm_vs_pure_json_max_abs_diff": max_abs_diff,
            "lgbm_vs_pure_json_mean_abs_diff": mean_abs_diff,
            "pure_stacked_tree_ms_per_block": round(tree_ms, 3),
            "stage2_top_features_by_gain": s2_top,
        },
        "total_runtime_seconds": round(time.perf_counter() - t_all, 2),
    }

    if output_summary is not None:
        summary_file = Path(output_summary)
        summary_file.parent.mkdir(parents=True, exist_ok=True)
        summary_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Train a 2-stage stacked LightGBM sentence pruner via Domain GroupKFold "
            "and export compact pure-JSON weights."
        )
    )
    parser.add_argument(
        "--input",
        "-i",
        nargs="+",
        required=True,
        help="One or more teacher-labeled JSONL files (output of label_teacher_xprovence.py).",
    )
    parser.add_argument(
        "--output-weights",
        "-o",
        default="student_pruner_stacked_gbdt.json",
        help="Destination path for exported pure-JSON weights (default: student_pruner_stacked_gbdt.json).",
    )
    parser.add_argument(
        "--output-summary",
        default=None,
        help="Optional JSON path to save OOF evaluation & numerical alignment report.",
    )
    parser.add_argument("--n-folds", type=int, default=5, help="Outer GroupKFold splits (default: 5).")
    parser.add_argument("--inner-folds", type=int, default=4, help="Inner OOF stacking splits (default: 4).")
    parser.add_argument("--stage1-trees", type=int, default=95, help="Stage-1 tree count (default: 95).")
    parser.add_argument("--stage1-leaves", type=int, default=10, help="Stage-1 num_leaves (default: 10).")
    parser.add_argument("--stage1-max-depth", type=int, default=4, help="Stage-1 max_depth (default: 4).")
    parser.add_argument("--stage2-trees", type=int, default=45, help="Stage-2 tree count (default: 45).")
    parser.add_argument("--stage2-leaves", type=int, default=7, help="Stage-2 num_leaves (default: 7).")
    parser.add_argument("--stage2-max-depth", type=int, default=3, help="Stage-2 max_depth (default: 3).")
    parser.add_argument(
        "--min-child-samples",
        type=int,
        default=400,
        help="LightGBM min_child_samples (auto-capped on small datasets; default: 400).",
    )
    parser.add_argument(
        "--round-digits",
        type=int,
        default=7,
        help="JSON float rounding precision for exported trees (default: 7).",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42).")
    parser.add_argument("--n-jobs", type=int, default=8, help="LightGBM CPU threads (default: 8).")
    parser.add_argument(
        "--skip-bala-eval",
        action="store_true",
        help="Skip Bala-50%% packing evaluation during OOF reporting for faster runs.",
    )
    parser.add_argument(
        "--teacher-name",
        default="naver/xprovence-reranker-bgem3-v2",
        help="Teacher identifier recorded in exported weight metadata.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    train_and_export(
        args.input,
        args.output_weights,
        output_summary=args.output_summary,
        n_folds=args.n_folds,
        inner_folds=args.inner_folds,
        stage1_trees=args.stage1_trees,
        stage1_leaves=args.stage1_leaves,
        stage1_max_depth=args.stage1_max_depth,
        stage2_trees=args.stage2_trees,
        stage2_leaves=args.stage2_leaves,
        stage2_max_depth=args.stage2_max_depth,
        min_child_samples=args.min_child_samples,
        round_digits=args.round_digits,
        seed=args.seed,
        n_jobs=args.n_jobs,
        run_bala_eval=not args.skip_bala_eval,
        teacher_name=args.teacher_name,
    )


if __name__ == "__main__":
    main()
