"""Unit tests for LocalHFAsEmbedding parity, query prefix isolation, and default config fallback."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from reme.components.as_embedding.local_hf_as_embedding import (
    QUERY_INSTRUCT,
    LocalHFAsEmbedding,
    _DEFAULT_LOCAL_MODEL,
)
from reme.components.embedding_store.local_embedding_store import LocalEmbeddingStore
from reme.config import config_parser
from reme.config.config_parser import resolve_app_config
from reme.core.context import ApplicationContext


_EXPECTED_EXAM_QUERY_INSTRUCT = (
    "Instruct: Given a user question about past conversations, retrieve relevant "
    "conversation turns that answer or provide evidence for the question.\nQuery: "
)


def _find_local_model_dir() -> Path | None:
    env_dir = os.getenv("STENO_TEST_LOCAL_MODEL_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        if (p / "config.json").is_file() and (p / "model.safetensors").is_file():
            return p
    sibling = Path(__file__).resolve().parents[3] / "model-release" / "steno-qwen3-embedding-0.6b-v2-mrl"
    if (sibling / "config.json").is_file() and (sibling / "model.safetensors").is_file():
        return sibling
    return None


def test_default_model_and_query_prefix_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STENO_LOCAL_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("STENO_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMBEDDING_MODEL_NAME", raising=False)

    emb = LocalHFAsEmbedding(name="default")
    assert _DEFAULT_LOCAL_MODEL == "YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl"
    assert emb.model_name == "YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl"
    assert emb.dimensions == 1024
    assert QUERY_INSTRUCT == _EXPECTED_EXAM_QUERY_INSTRUCT
    assert emb.query_prefix == _EXPECTED_EXAM_QUERY_INSTRUCT

    q = "What was decided about Friday's release?"
    formatted_q = emb.format_input(q, is_query=True)
    assert formatted_q == _EXPECTED_EXAM_QUERY_INSTRUCT + q
    # Idempotent: never double-prefix
    assert emb.format_input(formatted_q, is_query=True) == formatted_q
    # Documents receive NO prefix
    assert emb.format_input(q, is_query=False) == q

    monkeypatch.setenv("STENO_LOCAL_EMBEDDING_MODEL", "Qwen/Qwen3-Embedding-0.6B")
    assert emb.model_name == "Qwen/Qwen3-Embedding-0.6B"


@pytest.mark.asyncio
async def test_embedding_store_separates_query_and_doc_cache_keys(tmp_path: Path) -> None:
    calls: list[tuple[list[str], bool]] = []

    class _StubLocalHF(LocalHFAsEmbedding):
        async def __call__(
            self,
            inputs: list[Any],
            *,
            is_query: bool = False,
            **kwargs: Any,
        ) -> list[list[float]]:
            calls.append(([str(x) for x in inputs], bool(is_query)))
            val = 1.0 if is_query else 0.5
            return [[val] * self.dimensions for _ in inputs]

    ctx = ApplicationContext(workspace_dir=str(tmp_path))
    as_emb = _StubLocalHF(name="default", dimensions=4, app_context=ctx)
    ctx.components["as_embedding"] = {"default": as_emb}
    store = LocalEmbeddingStore(name="default", as_embedding="default", app_context=ctx)
    await store.start()
    try:
        doc_vec = await store.get_embedding("same text")
        q_vec = await store.get_embedding("same text", is_query=True)
        q_vec_cached = await store.get_embedding("same text", is_query=True)
        assert doc_vec is not None and q_vec is not None and q_vec_cached is not None
        assert np.allclose(doc_vec, np.full(4, 0.5, dtype=np.float16))
        assert np.allclose(q_vec, np.full(4, 1.0, dtype=np.float16))
        assert np.allclose(q_vec_cached, q_vec)
        assert calls == [(["same text"], False), (["same text"], True)]
    finally:
        await store.close()


def test_default_config_graceful_fallback_without_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_parser, "_has_local_hf_runtime", lambda: False)
    cfg = resolve_app_config(log_config=False, _environment={})
    comps = cfg["components"]
    assert "default" not in comps.get("as_embedding", {})
    assert "default" not in comps.get("embedding_store", {})
    assert comps["file_store"]["default"]["embedding_store"] == ""


def test_default_config_enables_local_hf_when_runtime_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_parser, "_has_local_hf_runtime", lambda: True)
    cfg = resolve_app_config(log_config=False, _environment={})
    comps = cfg["components"]
    assert comps["as_embedding"]["default"]["backend"] == "local_hf"
    assert comps["as_embedding"]["default"]["model"] == "YueNing0327/steno-qwen3-embedding-0.6b-v2-mrl"
    assert comps["embedding_store"]["default"]["backend"] == "local"
    assert comps["file_store"]["default"]["embedding_store"] == "default"

    cfg_disabled = resolve_app_config(log_config=False, _environment={"STENO_EMBEDDING_ENABLED": "0"})
    comps_disabled = cfg_disabled["components"]
    assert "default" not in comps_disabled.get("as_embedding", {})
    assert "default" not in comps_disabled.get("embedding_store", {})
    assert comps_disabled["file_store"]["default"]["embedding_store"] == ""


@pytest.mark.asyncio
async def test_local_hf_weight_cosine_parity_with_exam_encoder() -> None:
    if importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None:
        pytest.skip("torch/transformers not installed in current Python environment")
    model_dir = _find_local_model_dir()
    if model_dir is None:
        pytest.skip("local distilled 0.6b-v2-mrl weights not present")

    import torch
    import torch.nn.functional as F
    from transformers import AutoModel, AutoTokenizer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if (device == "cuda" and torch.cuda.is_bf16_supported()) else torch.float32

    queries = [
        "这周五还要不要发版？",
        "What did I decide about the database migration deadline?",
    ]
    docs = [
        "User: 这周五先别发版，改到下周二再看。",
        "User: Let's move the PostgreSQL migration to next Thursday.",
    ]

    # Reference exam encoder (matches precompute_embeddings.py)
    tok = AutoTokenizer.from_pretrained(str(model_dir), padding_side="left")
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    ref_model = AutoModel.from_pretrained(str(model_dir), torch_dtype=dtype).to(device).eval()

    def _ref_encode(texts: list[str], *, is_query: bool) -> np.ndarray:
        formatted = [
            (_EXPECTED_EXAM_QUERY_INSTRUCT + t.strip()) if is_query else t.strip()
            for t in texts
        ]
        batch = tok(formatted, padding=True, truncation=True, max_length=1024, return_tensors="pt").to(device)
        with torch.inference_mode():
            h = ref_model(**batch).last_hidden_state
            emb = h[:, -1, :1024]
            emb = F.normalize(emb.float(), p=2, dim=-1).cpu().numpy().astype(np.float32)
        return emb

    ref_q = _ref_encode(queries, is_query=True)
    ref_q0_single = _ref_encode([queries[0]], is_query=True)[0]
    ref_d = _ref_encode(docs, is_query=False)
    del ref_model, tok
    if device == "cuda":
        torch.cuda.empty_cache()

    prod_emb = LocalHFAsEmbedding(
        name="default",
        model=str(model_dir),
        dimensions=1024,
        local_files_only=True,
        device=device,
    )
    prod_q = np.asarray(await prod_emb(queries, is_query=True), dtype=np.float32)
    prod_q0_single = np.asarray(await prod_emb.embed_query(queries[0]), dtype=np.float32)
    prod_d = np.asarray(await prod_emb(docs, is_query=False), dtype=np.float32)
    prod_q0_as_doc = np.asarray((await prod_emb([queries[0]], is_query=False))[0], dtype=np.float32)

    assert prod_q.shape == (len(queries), 1024)
    assert prod_d.shape == (len(docs), 1024)
    assert prod_q0_single.shape == (1024,)

    # L2 unit norm check
    assert np.allclose(np.linalg.norm(prod_q, axis=-1), 1.0, atol=1e-4)
    assert np.allclose(np.linalg.norm(prod_d, axis=-1), 1.0, atol=1e-4)

    # Exact cosine parity > 0.9999 with exam encoder
    for i in range(len(queries)):
        cos_q = float(np.dot(prod_q[i], ref_q[i]))
        assert cos_q > 0.9999, f"Query {i} parity mismatch: cos={cos_q}"
    for i in range(len(docs)):
        cos_d = float(np.dot(prod_d[i], ref_d[i]))
        assert cos_d > 0.9999, f"Doc {i} parity mismatch: cos={cos_d}"

    assert float(np.dot(prod_q0_single, ref_q0_single)) > 0.9999
    # Query prefix actually differentiates query vs document representation
    assert float(np.dot(prod_q0_single, prod_q0_as_doc)) < 0.999
