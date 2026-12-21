# `rb_v10_distill_bala` — 38.12 KB Pure-CPU Stacked-GBDT Context Pruner & Bala Packer

A zero-dependency, pure-Python sentence-level context pruner distilled from
[`naver/xprovence-reranker-bgem3-v2`](https://huggingface.co/naver/xprovence-reranker-bgem3-v2)
(568M parameters) into a **38.12 KB** two-stage stacked GBDT JSON model, paired with
a submodular budget packer (`bala_packer.py`) and structural guardrails (`v2_guard.py`).

## Highlights

- **Zero VRAM & Zero Runtime Dependencies**: Inference runs 100% on CPU using only
  the Python standard library (`PureJsonStackedGBDT` + `weights/student_pruner_stacked_gbdt.json`,
  39,033 bytes). No PyTorch, Transformers, LightGBM, or NumPy needed at inference time.
- **Fast**: ~`1.88 ms/block` for two-stage tree inference (~`7.11 ms/block` end-to-end
  including feature extraction, Bala packing, and substring fidelity verification).
- **100% Exact Substring Fidelity**: Every kept segment is sliced verbatim from the
  original text (`[...]` marks omitted spans). User turns, short assistant turns
  (`<= 120` tokens), temporal anchor sentences, and boundaries are hard-locked.
- **High Teacher Fidelity**: On 5-Fold Domain GroupKFold (90 unseen domains, 4,673 blocks,
  281,045 sentences), achieves **93.98%** Bala-50% teacher probability mass retention
  (`+9.49 pp` over zero-parameter rule baseline) with a train/OOF within-block AUC gap
  of only `0.0002` and `5.69e-7` max numerical diff vs native LightGBM.

---

## Directory Layout

```text
rb_v10_distill_bala/
├── weights/
│   └── student_pruner_stacked_gbdt.json   # Pre-trained 38.12 KB 2-stage stacked GBDT
├── __init__.py                            # Public inference API
├── sentence_split.py                      # Lossless character-span sentence splitter
├── features.py                            # 33-dim zero-vocab pure-CPU Stage-1 features
├── stacked_features.py                    # 28-dim whole-block trajectory Stage-2 features
├── json_tree.py                           # Pure-Python GBDT evaluator & LightGBM JSON exporter
├── bala_packer.py                         # Submodular budget packer + fidelity verifier
├── v2_guard.py                            # Structural guardrails & transcript folding
└── training/                              # Optional offline distillation toolkit
    ├── label_teacher_xprovence.py         # Offline XProvence-v2 teacher soft-labeler
    └── train_stacked_pruner.py            # 5-Fold Domain GroupKFold trainer & JSON exporter
```

---

## Quick Start: Inference (Zero Dependencies)

Use the bundled `38.12 KB` weights directly in Python without installing any ML frameworks:

```python
from reme.twinwake.rb_v10_distill_bala import (
    fold_long_assistant_text,
    fold_transcript_assistants,
    load_default_pruner,
)

# 1) Fold a single long assistant message
folded_text, was_folded, orig_toks, new_toks = fold_long_assistant_text(
    long_assistant_reply,
    question="What is the hotel cost and confirmation code?",
    same_turn_user="Please confirm the Grand Plaza rate and booking code.",
    target_ratio=0.62,
)

# 2) Fold all long assistant turns inside a multi-turn transcript
#    (user turns and short assistant turns <= 120 tokens remain 100% verbatim)
folded_transcript, stats = fold_transcript_assistants(
    transcript_text,
    question="What is the hotel cost and confirmation code?",
)

# 3) Or load the raw 2-stage stacked GBDT evaluator directly
pruner = load_default_pruner()
```

In TwinWake L4 packing (`reme/twinwake/l4_pack.py`), the pruner is controlled by the
environment variable `REME_TWINWAKE_RB10_PRUNER` (`1` to enable, `0` to disable).

---

## Reproduce Training / Distill Your Own Weights

> **Note**: Heavy ML packages are **only required for offline training**, never for inference.

### 1. Install Training Dependencies

```bash
# Step 1 (Teacher soft-labeling on GPU/CPU):
pip install torch transformers safetensors huggingface_hub numpy

# Step 2 (Stacked GBDT distillation & JSON export on CPU):
pip install lightgbm numpy scipy scikit-learn
```

### 2. Prepare Input JSONL Data

Create a JSONL file (e.g., `data/raw_samples.jsonl`) where each line is a JSON object:

```json
{
  "sample_id": "conv_001_turn_4",
  "domain": "travel_planning",
  "question": "What is the hotel cost and confirmation code?",
  "same_turn_user": "Can you summarize my itinerary?",
  "assistant_text": "Sure! Your flight departs on 2026-05-14 ... confirmation code ZX-9042 ..."
}
```

- **Required fields**: `question`, `assistant_text`.
- **Optional fields**: `sample_id`, `domain` (used for strict Domain GroupKFold; defaults
  to `"default"`), `source`, `same_turn_user`, `orig_tokens`, `sentences` (if omitted,
  `split_sentences` automatically generates lossless character-offset spans).

### 3. Step 1 — Offline Teacher Soft-Labeling (`XProvence-v2`)

Run the VRAM-safe length-adaptive teacher labeler (`peak VRAM ~1-4 GB` in BF16).
Both standalone script execution (does not require installing full ReMe) and
`python -m` module execution are supported:

```bash
python reme/twinwake/rb_v10_distill_bala/training/label_teacher_xprovence.py \
    --input data/raw_samples.jsonl \
    --output data/teacher_labels.jsonl \
    --meta-output data/teacher_meta.json
```

Useful flags:
- `--model naver/xprovence-reranker-bgem3-v2` (default)
- `--device auto` (`cuda` / `cpu`)
- `--max-len 3072` and `--max-padded-tokens 8192` (tune for smaller GPUs)
- `--hf-cache ./_hf_cache` (optional local Hugging Face cache directory)

### 4. Step 2 — 5-Fold Domain GroupKFold Stacked Distillation & JSON Export

Train the zero-leakage two-stage stacked LightGBM student and export a drop-in pure-JSON
weight file:

```bash
python reme/twinwake/rb_v10_distill_bala/training/train_stacked_pruner.py \
    --input data/teacher_labels.jsonl \
    --output-weights ./student_pruner_stacked_gbdt.json \
    --output-summary ./eval_stacked_summary.json
```

You can pass multiple JSONL files to `--input` (e.g., `--input part1.jsonl part2.jsonl`).
After training, the script automatically verifies numerical alignment between
`PureJsonStackedGBDT` and native LightGBM and reports the exported JSON size and
pure-CPU latency.

To use your newly trained weights at inference time:

```python
from reme.twinwake.rb_v10_distill_bala import load_default_pruner

custom_pruner = load_default_pruner("./student_pruner_stacked_gbdt.json")
```
