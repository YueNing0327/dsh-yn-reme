"""Offline teacher soft-labeling CLI using `naver/xprovence-reranker-bgem3-v2`.

Implements the XProvence XLMRoberta architecture & tokenization protocol without
requiring `spacy`, aligned 1:1 to lossless `split_sentences` character spans,
and uses VRAM-safe length-adaptive batching to avoid GPU OOM / paging.

Input JSONL schema (one record per line):
  Required:
    - "question": str                # Query / user question for relevance scoring
    - "assistant_text": str          # Raw long assistant turn text to prune
  Optional:
    - "sample_id": str               # Unique sample identifier (auto-generated if omitted)
    - "domain": str                  # Group key for Domain GroupKFold (default: "default")
    - "source": str                  # Dataset split/source tag (default: "custom")
    - "same_turn_user": str          # Same-turn user prompt (default: "")
    - "orig_tokens": int             # Approximate token count (computed if omitted)
    - "sentences": list[dict]        # Pre-split spans [{"idx", "start", "end", "text"}]
                                     # (auto-split via `split_sentences` if omitted)

Output JSONL schema:
  Same fields as input, with `"ranking_score"` and per-sentence `"p_teacher"` in [0, 1].

Example:
  python -m reme.twinwake.rb_v10_distill_bala.training.label_teacher_xprovence \\
      --input data/raw_samples.jsonl \\
      --output data/teacher_labels.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import string
import sys
import time
from typing import Any, Sequence

if __package__ in (None, ""):
    _TWINWAKE_DIR = str(Path(__file__).resolve().parent.parent.parent)
    if _TWINWAKE_DIR not in sys.path:
        sys.path.insert(0, _TWINWAKE_DIR)
    from rb_v10_distill_bala.sentence_split import (  # type: ignore[import-not-found]
        count_tokens_approx,
        split_sentences,
    )
else:
    from ..sentence_split import count_tokens_approx, split_sentences

DEFAULT_TEACHER_MODEL = "naver/xprovence-reranker-bgem3-v2"


def normalize_query(text: str) -> str:
    """Normalize query text following the XProvence preprocessing protocol."""
    text = text.lower()
    text = "".join(ch for ch in text if ch not in string.punctuation)
    return " ".join(text.split())


def prepare_sample_record(raw: dict[str, Any], index: int) -> dict[str, Any]:
    """Validate and normalize a raw input JSONL record for teacher labeling."""
    assistant_text = str(raw.get("assistant_text", ""))
    question = str(raw.get("question", ""))
    if not assistant_text.strip():
        raise ValueError(f"Record #{index} is missing non-empty 'assistant_text'.")

    sentences = raw.get("sentences")
    if not sentences:
        spans = split_sentences(assistant_text)
        sentences = [
            {"idx": s.idx, "start": s.start, "end": s.end, "text": s.text}
            for s in spans
        ]

    orig_tokens = raw.get("orig_tokens")
    if orig_tokens is None:
        orig_tokens = count_tokens_approx(assistant_text)

    return {
        "sample_id": str(raw.get("sample_id", f"sample_{index:06d}")),
        "source": str(raw.get("source", "custom")),
        "domain": str(raw.get("domain", "default")),
        "key": str(raw.get("key", raw.get("sample_id", f"sample_{index:06d}"))),
        "question": question,
        "same_turn_user": str(raw.get("same_turn_user", "")),
        "assistant_text": assistant_text,
        "orig_tokens": int(orig_tokens),
        "sentences": sentences,
    }


def make_vram_safe_batches(
    order: Sequence[int],
    lengths: Sequence[int],
    *,
    max_padded_tokens: int = 8192,
    max_batch_size: int = 16,
) -> list[list[int]]:
    """Group length-sorted item indices into VRAM-safe batches.

    Adaptive caps prevent quadratic attention memory spikes on long chunks while
    keeping short chunks tightly packed (peak VRAM typically 1-4 GB in BF16).
    """
    batches: list[list[int]] = []
    cur: list[int] = []
    for idx in order:
        seq_len = int(lengths[idx])
        if seq_len > 2200:
            cap = 1
        elif seq_len > 1400:
            cap = min(2, max_batch_size)
        elif seq_len > 900:
            cap = min(4, max_batch_size)
        elif seq_len > 550:
            cap = min(8, max_batch_size)
        else:
            cap = max_batch_size

        if cur and (len(cur) >= cap or (len(cur) + 1) * seq_len > max_padded_tokens):
            batches.append(cur)
            cur = [idx]
        else:
            cur.append(idx)
    if cur:
        batches.append(cur)
    return batches


def _require_teacher_deps():
    try:
        import numpy as np
        import torch
        from torch import nn
        import torch.nn.functional as F
        from torch.nn.utils.rnn import pad_sequence
        from huggingface_hub import hf_hub_download
        from safetensors.torch import load_file as load_safetensors
        from transformers import (
            AutoConfig,
            AutoTokenizer,
            XLMRobertaConfig,
            XLMRobertaModel,
            XLMRobertaPreTrainedModel,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Teacher labeling requires optional training dependencies. Install them with:\n"
            "  pip install torch transformers safetensors huggingface_hub numpy"
        ) from exc
    return (
        np,
        torch,
        nn,
        F,
        pad_sequence,
        hf_hub_download,
        load_safetensors,
        AutoConfig,
        AutoTokenizer,
        XLMRobertaConfig,
        XLMRobertaModel,
        XLMRobertaPreTrainedModel,
    )


def load_xprovence(repo_id: str = DEFAULT_TEACHER_MODEL, device: str = "auto"):
    """Load `naver/xprovence-reranker-bgem3-v2` weights directly without spacy."""
    (
        _np,
        torch,
        nn,
        _F,
        _pad_sequence,
        hf_hub_download,
        load_safetensors,
        AutoConfig,
        AutoTokenizer,
        XLMRobertaConfig,
        XLMRobertaModel,
        XLMRobertaPreTrainedModel,
    ) = _require_teacher_deps()

    class XProvenceDirect(XLMRobertaPreTrainedModel):
        """Weight-compatible XProvence head (ranking + token compression)."""

        def __init__(self, config):
            super().__init__(config)
            num_labels = getattr(config, "num_labels", 2)
            self.num_labels = num_labels
            self.roberta = XLMRobertaModel(config)
            output_dim = config.hidden_size

            self.classifier = nn.Linear(output_dim, num_labels)
            drop_out = getattr(config, "cls_dropout", None)
            drop_out = config.hidden_dropout_prob if drop_out is None else drop_out
            self.dropout = nn.Dropout(drop_out)

            self.token_dropout = nn.Dropout(drop_out)
            self.token_classifier = nn.Linear(config.hidden_size, 2)
            self.post_init()

        def forward(self, input_ids, attention_mask):
            outputs = self.roberta(input_ids=input_ids, attention_mask=attention_mask)
            encoder_layer = outputs[0]
            pooled_output = self.dropout(outputs["pooler_output"])
            ranking_logits = self.classifier(pooled_output)
            compression_logits = self.token_classifier(self.token_dropout(encoder_layer))
            ranking_scores = ranking_logits[:, 0]
            return compression_logits, ranking_scores

    resolved_device = (
        ("cuda" if torch.cuda.is_available() else "cpu")
        if device == "auto"
        else device
    )

    t0 = time.perf_counter()
    cfg = AutoConfig.from_pretrained(repo_id, trust_remote_code=False)
    xlm_cfg = XLMRobertaConfig.from_dict(cfg.to_dict())
    tokenizer = AutoTokenizer.from_pretrained(repo_id)
    weights_path = hf_hub_download(repo_id=repo_id, filename="model.safetensors")
    state_dict = load_safetensors(weights_path)

    model = XProvenceDirect(xlm_cfg)
    missing, unexpected = model.load_state_dict(state_dict, strict=False)
    real_missing = [k for k in missing if "position_ids" not in k]
    if real_missing or unexpected:
        raise RuntimeError(
            f"Weight mismatch loading {repo_id}! missing={real_missing}, unexpected={unexpected}"
        )

    model.eval()
    if resolved_device.startswith("cuda") and torch.cuda.is_available():
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        model = model.to(device=resolved_device, dtype=dtype)
    else:
        resolved_device = "cpu"
        model = model.to(device="cpu")

    dt = time.perf_counter() - t0
    print(
        f"Loaded {repo_id} on {resolved_device} in {dt:.2f}s "
        f"(max_pos={xlm_cfg.max_position_embeddings})",
        flush=True,
    )
    return model, tokenizer, xlm_cfg, resolved_device


def build_sample_chunks(
    question: str,
    sentences: Sequence[dict[str, Any]],
    tokenizer: Any,
    *,
    max_len: int = 3072,
) -> list[tuple[Any, list[tuple[int, int, int]]]]:
    """Build XProvence token sequences, splitting only when exceeding `max_len`.

    Returns list of `(input_ids_1d_tensor, [(sent_idx, tok_start, tok_end), ...])`.
    """
    import torch

    cls_id = [tokenizer.cls_token_id]
    sep_id = [tokenizer.sep_token_id]
    eos_id = [tokenizer.eos_token_id]

    q_toks = tokenizer.encode(normalize_query(question), add_special_tokens=False)
    if not q_toks and question:
        q_toks = tokenizer.encode(question, add_special_tokens=False)[:256]
    prefix = cls_id + q_toks + sep_id
    left_0 = len(prefix)
    avail = max(1, max_len - left_0 - 1)

    chunks: list[tuple[Any, list[tuple[int, int, int]]]] = []
    cur_ids = list(prefix)
    cur_coords: list[tuple[int, int, int]] = []
    left = left_0

    for j, sent in enumerate(sentences):
        tok_in = (" " if j != 0 else "") + str(sent["text"])
        s_toks = tokenizer.encode(tok_in, add_special_tokens=False)
        if not s_toks:
            cur_coords.append((int(sent["idx"]), left, left))
            continue
        if len(s_toks) > avail:
            s_toks = s_toks[:avail]
        if left + len(s_toks) > max_len - 1:
            if cur_coords:
                chunks.append((torch.tensor(cur_ids + eos_id, dtype=torch.long), cur_coords))
            cur_ids = list(prefix) + s_toks
            cur_coords = [(int(sent["idx"]), left_0, left_0 + len(s_toks))]
            left = left_0 + len(s_toks)
        else:
            cur_coords.append((int(sent["idx"]), left, left + len(s_toks)))
            cur_ids.extend(s_toks)
            left += len(s_toks)

    if cur_coords:
        chunks.append((torch.tensor(cur_ids + eos_id, dtype=torch.long), cur_coords))
    return chunks


def run_teacher_labeling(
    input_paths: Sequence[str | Path],
    output_path: str | Path,
    *,
    model_id: str = DEFAULT_TEACHER_MODEL,
    device: str = "auto",
    max_len: int = 3072,
    max_padded_tokens: int = 8192,
    max_batch_size: int = 16,
    hf_cache: str | Path | None = None,
    meta_output: str | Path | None = None,
) -> dict[str, Any]:
    """Run offline XProvence teacher labeling over one or more JSONL files."""
    if hf_cache is not None:
        os.environ["HF_HOME"] = str(Path(hf_cache).resolve())
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    np, torch, _nn, F, pad_sequence, *_ = _require_teacher_deps()

    samples: list[dict[str, Any]] = []
    for p in input_paths:
        with Path(p).open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                samples.append(prepare_sample_record(json.loads(line), len(samples)))

    if not samples:
        raise ValueError("No non-empty records found in input JSONL file(s).")

    model, tokenizer, cfg, resolved_device = load_xprovence(model_id, device=device)
    effective_max_len = min(int(max_len), int(cfg.max_position_embeddings) - 4)
    pad_id = tokenizer.pad_token_id

    items: list[tuple[int, int, Any, list[tuple[int, int, int]]]] = []
    for s_idx, sample in enumerate(samples):
        chunks = build_sample_chunks(
            sample["question"], sample["sentences"], tokenizer, max_len=effective_max_len
        )
        for c_idx, (ids, coords) in enumerate(chunks):
            items.append((s_idx, c_idx, ids, coords))

    lengths = [len(it[2]) for it in items]
    order = sorted(range(len(items)), key=lambda i: lengths[i])
    batches = make_vram_safe_batches(
        order,
        lengths,
        max_padded_tokens=max_padded_tokens,
        max_batch_size=max_batch_size,
    )
    print(
        f"Prepared {len(items)} chunks from {len(samples)} samples in {len(batches)} "
        f"VRAM-safe batches (max_seq_len={max(lengths)}, p95={int(np.percentile(lengths, 95))})",
        flush=True,
    )

    sent_probs_per_sample: list[dict[int, float]] = [{} for _ in samples]
    ranking_per_sample: list[float] = [0.0 for _ in samples]

    t0 = time.perf_counter()
    done = 0
    with torch.inference_mode():
        for b_num, batch_idxs in enumerate(batches, start=1):
            ids_list = [items[i][2] for i in batch_idxs]
            ids = pad_sequence(ids_list, batch_first=True, padding_value=pad_id).to(resolved_device)
            mask = (ids != pad_id).to(resolved_device)
            comp_logits, rank_scores = model(ids, mask)
            probs = F.softmax(comp_logits.float(), dim=-1)[:, :, 1].cpu().numpy()
            rscores = rank_scores.float().cpu().numpy()
            del ids, mask, comp_logits, rank_scores

            for b_pos, item_idx in enumerate(batch_idxs):
                s_idx, c_idx, _, coords = items[item_idx]
                p_row = probs[b_pos]
                if c_idx == 0:
                    ranking_per_sample[s_idx] = float(rscores[b_pos])
                for sent_id, ts, te in coords:
                    if te > ts:
                        sent_probs_per_sample[s_idx][sent_id] = float(np.mean(p_row[ts:te]))
                    else:
                        sent_probs_per_sample[s_idx][sent_id] = 0.0

            done += len(batch_idxs)
            if resolved_device.startswith("cuda") and (
                b_num % 40 == 0 or lengths[batch_idxs[-1]] > 1400
            ):
                torch.cuda.empty_cache()

            if b_num % 50 == 0 or b_num == len(batches):
                elapsed = time.perf_counter() - t0
                mem_mb = (
                    torch.cuda.memory_allocated() / (1024 * 1024)
                    if resolved_device.startswith("cuda")
                    else 0.0
                )
                print(
                    f"  [{done}/{len(items)}] chunks (batch {b_num}/{len(batches)}, "
                    f"bs={len(batch_idxs)}, len={lengths[batch_idxs[-1]]}, "
                    f"alloc={mem_mb:.0f}MB) in {elapsed:.1f}s",
                    flush=True,
                )

    label_sec = time.perf_counter() - t0
    if resolved_device.startswith("cuda"):
        del model
        torch.cuda.empty_cache()

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    all_p: list[float] = []
    domains: set[str] = set()
    with out_file.open("w", encoding="utf-8") as fh:
        for s_idx, sample in enumerate(samples):
            pmap = sent_probs_per_sample[s_idx]
            out_sents = []
            for s in sample["sentences"]:
                p = round(float(pmap.get(int(s["idx"]), 0.0)), 6)
                all_p.append(p)
                out_sents.append({**s, "p_teacher": p})
            domains.add(sample["domain"])
            rec = {
                **sample,
                "ranking_score": round(ranking_per_sample[s_idx], 6),
                "sentences": out_sents,
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    arr = np.asarray(all_p, dtype=np.float64)
    meta = {
        "teacher_model": model_id,
        "device": resolved_device,
        "gpu_name": (
            torch.cuda.get_device_name(0) if resolved_device.startswith("cuda") else "cpu"
        ),
        "num_samples": len(samples),
        "num_domains": len(domains),
        "num_chunks": len(items),
        "total_sentences": len(all_p),
        "label_seconds": round(label_sec, 2),
        "ms_per_sample": round(label_sec * 1000.0 / max(1, len(samples)), 2),
        "p_mean": round(float(arr.mean()), 4),
        "p_std": round(float(arr.std()), 4),
        "p_median": round(float(np.median(arr)), 4),
        "frac_gt_01": round(float((arr > 0.1).mean()), 4),
        "frac_gt_03": round(float((arr > 0.3).mean()), 4),
        "frac_gt_05": round(float((arr > 0.5).mean()), 4),
        "output_path": str(out_file),
    }
    if meta_output is not None:
        meta_file = Path(meta_output)
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(meta, indent=2, ensure_ascii=False), flush=True)
    return meta


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Offline teacher soft-labeling with naver/xprovence-reranker-bgem3-v2 "
            "and VRAM-safe length-adaptive batching."
        )
    )
    parser.add_argument(
        "--input",
        "-i",
        nargs="+",
        required=True,
        help="One or more input JSONL files containing raw samples.",
    )
    parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Destination JSONL path for teacher-labeled samples.",
    )
    parser.add_argument(
        "--meta-output",
        default=None,
        help="Optional JSON path to write labeling summary statistics.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_TEACHER_MODEL,
        help=f"Hugging Face model ID (default: {DEFAULT_TEACHER_MODEL}).",
    )
    parser.add_argument(
        "--device",
        default="auto",
        help="Device to run on: 'auto', 'cuda', 'cuda:0', or 'cpu' (default: auto).",
    )
    parser.add_argument(
        "--max-len",
        type=int,
        default=3072,
        help="Maximum sequence length per teacher chunk (default: 3072).",
    )
    parser.add_argument(
        "--max-padded-tokens",
        type=int,
        default=8192,
        help="Maximum padded token budget per adaptive batch (default: 8192).",
    )
    parser.add_argument(
        "--max-batch-size",
        type=int,
        default=16,
        help="Maximum batch size for short chunks (default: 16).",
    )
    parser.add_argument(
        "--hf-cache",
        default=None,
        help="Optional Hugging Face cache directory (sets HF_HOME).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    run_teacher_labeling(
        args.input,
        args.output,
        model_id=args.model,
        device=args.device,
        max_len=args.max_len,
        max_padded_tokens=args.max_padded_tokens,
        max_batch_size=args.max_batch_size,
        hf_cache=args.hf_cache,
        meta_output=args.meta_output,
    )


if __name__ == "__main__":
    main()
