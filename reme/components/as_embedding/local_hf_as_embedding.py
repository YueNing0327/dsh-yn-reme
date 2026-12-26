"""Optional local HuggingFace / Transformers embedding backend for Steno v3.

Zero hard dependencies at import time: `torch` and `transformers` are imported
lazily only when this backend is actually invoked (`backend: local_hf`).
Supports distilled `YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl` (default)
and upstream `Qwen/Qwen3-Embedding-0.6B` (1024-d MRL, last-token pooling,
L2-normalized, exact exam query instruction prefix).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import threading
from typing import Any

from .base_as_embedding import BaseAsEmbedding
from ...core.registry import R

_DEFAULT_LOCAL_MODEL = "YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl"
_DEFAULT_LOCAL_SUBDIR = "steno-qwen3-embedding-0.6b-v2-mrl"
_DEFAULT_MODEL_ARCHIVE_URL = (
    "https://github.com/YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl/"
    "releases/download/v2.0.0/steno-qwen3-embedding-0.6b-v2-mrl.zip"
)
_DEFAULT_MODEL_WEIGHTS_SHA256 = "3322a67a21d9d3b6e91b27367a149b8b49b0e4e876e33953dab4b4854a70bdac"
_DEFAULT_DIMENSIONS = 1024

# Exact query instruction prefix used in Steno v3 benchmarks (precompute_embeddings.py).
# Applied ONLY to queries (`is_query=True` / `embed_query`); documents receive NO prefix.
QUERY_INSTRUCT = (
    "Instruct: Given a user question about past conversations, retrieve relevant "
    "conversation turns that answer or provide evidence for the question.\nQuery: "
)


@R.register("local_hf")
class LocalHFAsEmbedding(BaseAsEmbedding):
    """Local HuggingFace causal/encoder embedding wrapper (no remote API calls)."""

    credential_cls = object  # type: ignore[assignment]
    default_endpoint = "local_hf"
    supports_query_prefix: bool = True

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("dimensions", _DEFAULT_DIMENSIONS)
        super().__init__(**kwargs)
        self._tokenizer: Any = None
        self._hf_model: Any = None
        self._device: str = "cpu"
        self._model_lock = threading.Lock()
        self._encode_lock = threading.Lock()

    @property
    def model_name(self) -> str:
        raw = (
            self.kwargs.get("model")
            or os.getenv("STENO_LOCAL_EMBEDDING_MODEL")
            or os.getenv("STENO_EMBEDDING_MODEL")
            or os.getenv("EMBEDDING_MODEL_NAME")
            or _DEFAULT_LOCAL_MODEL
        )
        return str(raw).strip() or _DEFAULT_LOCAL_MODEL

    @property
    def query_prefix(self) -> str:
        if "query_prefix" in self.kwargs and self.kwargs["query_prefix"] is not None:
            return str(self.kwargs["query_prefix"])
        return QUERY_INSTRUCT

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

    def format_input(self, text: str, *, is_query: bool = False) -> str:
        """Apply exact exam query prefix for queries; raw trimmed text for documents."""
        body = (str(text) if text is not None else "").strip()
        if is_query:
            prefix = self.query_prefix
            if prefix:
                if body.startswith(prefix):
                    return body
                return prefix + (body if body else " ")
        return body if body else " "

    def _is_valid_model_dir(self, path: Path) -> bool:
        return (
            path.is_dir()
            and (path / "config.json").is_file()
            and (
                (path / "model.safetensors").is_file()
                or (path / "pytorch_model.bin").is_file()
            )
        )

    def _download_default_archive(self, target_dir: Path) -> Path:
        import hashlib
        import ssl
        import urllib.request
        import zipfile

        try:
            import certifi
            ssl_ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            ssl_ctx = ssl.create_default_context()

        url = (os.getenv("STENO_MODEL_ARCHIVE_URL") or _DEFAULT_MODEL_ARCHIVE_URL).strip()
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        zip_path = target_dir.parent / (_DEFAULT_LOCAL_SUBDIR + ".zip.part")
        req = urllib.request.Request(url, headers={"User-Agent": "steno-local-hf/3.1.0"})
        with urllib.request.urlopen(req, timeout=600, context=ssl_ctx) as resp, zip_path.open("wb") as out:
            while True:
                buf = resp.read(1 << 20)
                if not buf:
                    break
                out.write(buf)
        target_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(target_dir)
        zip_path.unlink(missing_ok=True)
        weights = target_dir / "model.safetensors"
        if weights.is_file() and url == _DEFAULT_MODEL_ARCHIVE_URL:
            h = hashlib.sha256()
            with weights.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            actual = h.hexdigest().lower()
            if actual != _DEFAULT_MODEL_WEIGHTS_SHA256:
                raise RuntimeError(
                    f"SHA-256 mismatch for {weights}: got {actual}, expected {_DEFAULT_MODEL_WEIGHTS_SHA256}"
                )
        return target_dir

    def _resolve_model_source(self, *, local_only: bool = False) -> tuple[str, str | None]:
        """Resolve local directory path vs HuggingFace repo ID + cache_dir."""
        model_id = self.model_name
        cache_dir = self.cache_dir
        model_path = Path(model_id)
        if model_path.is_dir() and (model_path / "config.json").is_file():
            return str(model_path), None
        if model_id == _DEFAULT_LOCAL_MODEL:
            candidates: list[Path] = []
            if cache_dir:
                cpath = Path(cache_dir)
                candidates.append(cpath / _DEFAULT_LOCAL_SUBDIR)
                candidates.append(cpath)
            default_cache_root = Path.home() / ".cache" / "steno" / "models"
            candidates.append(default_cache_root / _DEFAULT_LOCAL_SUBDIR)
            for cand in candidates:
                if self._is_valid_model_dir(cand):
                    return str(cand), None
            if not local_only:
                dl_root = Path(cache_dir) if cache_dir else default_cache_root
                downloaded = self._download_default_archive(dl_root / _DEFAULT_LOCAL_SUBDIR)
                return str(downloaded), None
        return model_id, cache_dir

    def _ensure_model(self) -> None:
        if self._hf_model is not None and self._tokenizer is not None:
            return
        with self._model_lock:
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

            local_only = bool(self.kwargs.get("local_files_only", False))
            model_id, cache_dir = self._resolve_model_source(local_only=local_only)
            device = str(self.kwargs.get("device") or ("cuda" if torch.cuda.is_available() else "cpu"))
            dtype = torch.bfloat16 if (device.startswith("cuda") and torch.cuda.is_bf16_supported()) else torch.float32

            tokenizer = AutoTokenizer.from_pretrained(
                model_id,
                cache_dir=cache_dir,
                local_files_only=local_only,
                padding_side="left",
            )
            tokenizer.padding_side = "left"
            if tokenizer.pad_token is None:
                tokenizer.pad_token = tokenizer.eos_token

            try:
                hf_model = AutoModel.from_pretrained(
                    model_id,
                    cache_dir=cache_dir,
                    local_files_only=local_only,
                    dtype=dtype,
                ).to(device)
            except TypeError:
                hf_model = AutoModel.from_pretrained(
                    model_id,
                    cache_dir=cache_dir,
                    local_files_only=local_only,
                    torch_dtype=dtype,
                ).to(device)
            hf_model.eval()
            self._tokenizer = tokenizer
            self._hf_model = hf_model
            self._device = device

    def _encode_sync(self, inputs: list[str], *, is_query: bool = False) -> list[list[float]]:
        self._ensure_model()
        import torch
        import torch.nn.functional as F

        max_length = int(self.kwargs.get("max_length", 1024))
        texts = [self.format_input(t, is_query=is_query) for t in inputs]
        with self._encode_lock:
            batch = self._tokenizer(
                texts,
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors="pt",
            )
            batch = {k: v.to(self._device) for k, v in batch.items()}
            with torch.inference_mode():
                outputs = self._hf_model(**batch)
                hidden = outputs.last_hidden_state
                # Last-token pooling (Qwen3-Embedding standard; works with left padding)
                left_padding = bool(batch["attention_mask"][:, -1].sum() == batch["attention_mask"].shape[0])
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

    async def __call__(
        self,
        inputs: list[Any],
        *,
        is_query: bool = False,
        **kwargs: Any,
    ) -> list[list[float]]:
        if not inputs:
            return []
        str_inputs = [str(x) for x in inputs]
        return await asyncio.to_thread(self._encode_sync, str_inputs, is_query=bool(is_query))

    async def embed_query(self, query: str, **kwargs: Any) -> list[float]:
        """Encode a single search query with the exact Steno v3 query instruction prefix."""
        vectors = await self([query], is_query=True, **kwargs)
        return vectors[0] if vectors else []

    async def embed_queries(self, queries: list[str], **kwargs: Any) -> list[list[float]]:
        """Encode multiple search queries with the exact Steno v3 query instruction prefix."""
        if not queries:
            return []
        return await self(queries, is_query=True, **kwargs)
