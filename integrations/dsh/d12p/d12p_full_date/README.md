# D12P local source reader

The reader adds authorized user quotations and a verified date display to one existing memory packet. The default mode is `full_date`. It does not write history, request a chat completion, or schedule reminders.

## Minimal integration

Use Python 3.11 or later. The original-material fallback uses only the standard library. Full inference additionally requires NumPy, tiktoken, IANA time-zone data, the sibling `d12p_vectors` runtime, verified local parameters, and a compatible local embedding provider. The tokenizer uses a preinstalled cl100k_base vocabulary only. Set `TIKTOKEN_CACHE_DIR` to its cache directory or call `configure_tokenizer(path)` with the file. The reader verifies its SHA-256 and never downloads it.

Authorization must be established by the calling application. Each `packet` includes `authorized=True`, an immutable domain identifier, the original question, an offset-bearing ISO time in `now`, an integer cutoff in `base`, explicit exclusions in `denied`, and chronological authorized `turns`. Each turn has `id`, `domain`, `allowed=True`, `time`, `user`, and optionally an assistant field, knowledge time and a stable source identifier. Provide the original D12P `memory` and ordered candidate IDs in `pool`, `vector`, `keyword`, `summary`. The optional per-request `nodes` and `summary_groups` retain source references and state changes.

```python
from d12p_full_date import open_reader, render_baseline

def read_current_turn(packet, encode):
    if "memory" not in packet:
        packet = render_baseline(packet)
    with open_reader(provider=encode) as read:
        return read(packet)
```

For a host-selected list, set `selected` to the chosen turn IDs in the original order. Supply a stable `source` on each visible row and an optional `contract`. The helper renders complete quotations only. Hosts reserving room for other original material may set `limit` below 4,500 tokens. Set `baseline_limit` no higher than that limit for original allocation. The internal dated headers are stable formatting identifiers. Use the returned `source_map` to resolve the actual underlying records. Keep `accepted`, `source_binding` and `source_map` intact. Reconstruct the packet after any changes to underlying text or permissions. Empty selections preserve the insertion boundary for authorized calendar recall.

Local providers accept a list of exact UTF-8 text strings and return finite, normalized float32 vectors of shape `(n,1024)` in the original order. Without an explicit provider the reader selects the sibling local adapter. No host import paths or global network settings are changed. Keep one session per authorization scope. Leave the context manager to release its cache. Reject invalid, revoked, future and cross-domain inputs before downstream use.

## Controls and rollback

- `read(packet)` selects `full_date`. The display revalidates already selected, time-eligible user statements. It can add at most 256 tokens within the 4,500-token total memory cap.
- `read(packet, "full")` omits only the date display. `read(packet, "D12P")` or `open_reader(enabled=False)` preserves the original authenticated memory. Disable the outer integration as well to bypass all supplementary preparation.
- `open_reader(vector_mode="off")` explicitly removes the embedding path. This mode still needs authorized reader parameters.
- Missing or invalid required parameters result in an explicit original-material fallback with `audit.reason == "weights_unavailable"`. A missing provider is reported as `provider_unavailable`. Without a tokenizer the caller is responsible for the cap on unchanged original material. This package never sends it anywhere.
- Only pass the returned `memory` to the original answer path. To reverse both layers, use `restore(memory, audit.get("display", {}).get("edits", []))`, then `restore(plain, audit["edits"])`. Retain audit data privately. Only record a shown key after an actual display.

## Local model files and attribution

This source distribution contains no checkpoint parameters, user records, question banks, credentials or stored vectors. A user with rights to the approved model set can run `python -m d12p_vectors.weights install SOURCE` and `python -m d12p_vectors.weights verify`. Do not publish or redistribute private model files.

See `public_manifest.json` for the source and external interface digests. See `NOTICE` for third-party acknowledgements and the original license notices. This distribution preserves the reader algorithms while moving imports into one package, externalizing local parameters, checking the authorization of the host's quotation mapping and providing a reversible display layer.

## Trusted-host boundary

Use render_baseline and its signed source mapping for new integrations. Direct
memory inputs without source_map are reserved for a trusted upstream D12P packer.
Only that host can authenticate the legacy packet and its partial fragments.
Do not pass arbitrary client-written memory to this compatibility interface.
Never send the mapping, history, or the local audit to the answer service.
