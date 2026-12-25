"""Optional local HuggingFace / Transformers embedding backend for Steno v3.

Zero hard dependencies at import time: `torch` and `transformers` are imported
lazily only when this backend is explicitly configured (`backend: local_hf`).
Supports Qwen3-Embedding-0.6B and distilled `qwen3-0.6b-v2-mt-mrl` (1024-d,
last-token pooling, L2-normalized).
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from .base_as_embedding import BaseAsEmbedding
from ...core.registry import R

_DEFAULT_LOCAL_MODEL = "Qwen/Qwen3-Embedding-0.6B"
_DEFAULT_DIMENSIONS = 1024


@R.register("local_hf")
class LocalHFAsEmbedding(BaseAsEmbedding):
    """Local HuggingFace causal/encoder embedding wrapper (no remote API calls)."""

    credential_cls = object  # type: ignore[assignment]
    default_endpoint = "local_hf"

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("dimensions", _DEFAULT_DIMENSIONS)
        super().__init__(**kwargs)
        self._tokenizer: Any = None
        self._hf_model: Any = None
        self._device: str = "cpu"

    @property
    def model_name(self) -> str:
        raw = (
            self.kwargs.get("model")
            or os.getenv("STENO_LOCAL_EMBEDDING_MODEL")
            or os.getenv("EMBEDDING_MODEL_NAME")
            or _DEFAULT_LOCAL_MODEL
        )
        return str(raw).strip() or _DEFAULT_LOCAL_MODEL

    @property
    def cache_dir(self) -> str | None:
        raw = (
            self.kwargs.get("cache_dir")
            or os.getenv("STENO_MODEL_CACHE_DIR")
            or os.getenv("HF_HOME")
            or ""
        )
        val = str(raw).strip()
        return val or None

    @property
    def vector_space(self) -> tuple[str, ...]:
        return (
            "local_hf",
            self.model_name,
            str(self.dimensions),
            self.cache_dir or "default_cache",
        )

    def _ensure_model(self) -> None:
        if self._hf_model is not None and self._tokenizer is not None:
            return
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer
        except ImportError as exc:
            raise ImportError(
                "LocalHFAsEmbedding requires optional packages `torch` and `transformers`. "
                "Install them in the Steno virtualenv or configure an OpenAI/Ollama embedding endpoint."
            ) from exc

        model_id = self.model_name
        cache_dir = self.cache_dir
        local_only = bool(self.kwargs.get("local_files_only", False))
        device = str(self.kwargs.get("device") or ("cuda" if torch.cuda.is_available() else "cpu"))
        dtype = torch.bfloat16 if (device.startswith("cuda") and torch.cuda.is_bf16_supported()) else torch.float32

        self._tokenizer = AutoTokenizer.from_pretrained(
            model_id,
            cache_dir=cache_dir,
            local_files_only=local_only,
            padding_side="left",
        )
        self._hf_model = AutoModel.from_pretrained(
            model_id,
            cache_dir=cache_dir,
            local_files_only=local_only,
            torch_dtype=dtype,
        ).to(device)
        self._hf_model.eval()
        self._device = device

    def _encode_sync(self, inputs: list[str]) -> list[list[float]]:
        self._ensure_model()
        import torch
        import torch.nn.functional as F

        max_length = int(self.kwargs.get("max_length", 1024))
        texts = [str(t) if t else " " for t in inputs]
        batch = self._tokenizer(
            texts,
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors="pt",
        )
        batch = {k: v.to(self._device) for k, v in batch.items()}
        with torch.no_grad():
            outputs = self._hf_model(**batch)
            hidden = outputs.last_hidden_state
            # Last-token pooling (Qwen3-Embedding standard; works with left padding)
            left_padding = (batch["attention_mask"][:, -1].sum() == batch["attention_mask"].shape[0])
            if left_padding:
                pooled = hidden[:, -1]
            else:
                seq_lens = batch["attention_mask"].sum(dim=1) - 1
                pooled = hidden[torch.arange(hidden.shape[0], device=hidden.device), seq_lens]
            dim = self.dimensions
            if pooled.shape[-1] > dim:
                pooled = pooled[:, :dim]
            pooled = F.normalize(pooled.float(), p=2, dim=-1)
        return pooled.cpu().tolist()

    async def __call__(self, inputs: list[Any], **kwargs: Any) -> list[list[float]]:
        if not inputs:
            return []
        str_inputs = [str(x) for x in inputs]
        return await asyncio.to_thread(self._encode_sync, str_inputs)
