# Local vectors and reader parameters

This adapter calls an existing loopback-only OpenAI-compatible local embedding service. It does not start a model, run downloads, fall back to a cloud service, follow redirects or use HTTP proxies. Importing the module does not send a request.

## Local checkpoint verification

The source bundle and wheel include [21 D12P inference files](external_weights.json) under `reader/`. The manifest name is retained for compatibility. The files are covered by the package's MITNC-1.0 notice. This does not relicense Ornn code or external models.

Run `python -m d12p_vectors.weights verify`. No initial import is required. Use a clean environment when upgrading from 4.0; older external files are not byte-compatible. For offline repair, `python -m d12p_vectors.weights install SOURCE` accepts the matching 4.1 `reader` directory and adds missing files only. It checks each input before copying and never replaces conflicting content. If a file is damaged, reinstall the clean wheel.

## Embedding contract

Use Python 3.12 with NumPy. By default, `LocalEmbeddings` connects to `127.0.0.1:18883` (configurable via `port` or `D12P_EMBEDDING_PORT`), auto-discovers the single model exposed at `/v1/models` (or pins a specific name via `model` / `D12P_EMBEDDING_MODEL`), and infers vector dimensions from the endpoint (or requests a specific size via `dimensions` / `D12P_EMBEDDING_DIMENSIONS`). Optional native tokenization for long inputs uses `native_port` / `D12P_NATIVE_PORT` (default `18975` on the default port) with configurable `max_tokens` and `eos_token_id`. The reference 4B encoder SHA-256 (`2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b`, 1,024 dimensions) remains supported for existing calibrated `t11` weights.

```python
from d12p_vectors import LocalEmbeddings

with LocalEmbeddings(scope="example", timeout=8.0, max_cache=4096) as encode:
    vectors = encode(["The appointment was moved to Friday."])
    assert vectors.ndim == 2 and vectors.shape[0] == 1
```

The host must approve text for the current domain and time before passing it to the adapter. Cache entries live in memory, are scoped to the adapter and are keyed by exact text digest. Use a distinct instance per active domain. Call `clear()` on revocation or other permission changes and close the associated reader session. Calling `bind_scope(new_name)` drops old entries on a domain switch. Set `max_cache=0` to disable the adapter cache.

The request limit applies across a batch. Unsupported dimensions, unavailability or timeout raise `EmbeddingUnavailable`. The host should use its documented fallback and avoid passing a partial vector table to the reader. For a long input, the adapter asks the local native tokenizer for the full sequence. Inputs over 4,096 tokens use segments of at most 4,095 content tokens plus EOS, followed by token-weighted pooling and unit normalization. Inputs over 4 MiB are rejected before transmission. Network services can keep their own operational logs. The adapter itself has no disk cache or text logs.

The [Ornn license notice](reader/t11/Ornn-LICENSE.txt) accompanies the existing reader code. The notice does not extend to unrelated datasets, model weights or external services.
