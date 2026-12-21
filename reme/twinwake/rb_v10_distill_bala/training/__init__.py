"""Offline distillation & training toolkit for `rb_v10_distill_bala`.

All runtime inference in `reme.twinwake.rb_v10_distill_bala` uses only the
Python standard library and the pre-trained 38.12 KB JSON weights.
Heavy ML dependencies (`torch`, `transformers`, `lightgbm`, `scikit-learn`,
`scipy`, `numpy`) are only required when running the offline training CLI
scripts in this subpackage:

- `label_teacher_xprovence.py`: Offline teacher soft-labeling with
  `naver/xprovence-reranker-bgem3-v2` and VRAM-safe length-adaptive batching.
- `train_stacked_pruner.py`: 5-Fold Domain GroupKFold zero-leakage two-stage
  stacked LightGBM distillation and compact pure-JSON weight export.
"""
