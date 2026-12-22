# Single-domain ReMe search integration

Install the reader package with its dependencies in the same Python environment
as the matching ReMe host. Provision a verified local cl100k vocabulary and
authorized model files separately. The public package carries no trained weights.
Use the normal authenticated service. This adapter adds no endpoint or model-facing
permission parameters.

```python
from pathlib import Path
from d12p_desktop import install
from d12p_full_date import configure_tokenizer

def connect(app, workspace, vocabulary_file, session_grants, encoder):
    configure_tokenizer(Path(vocabulary_file))

    def authorize(domain):
        # Supply a fresh trusted access decision at each call.
        if domain != "example":
            return {}
        return session_grants.snapshot(domain)

    return install(app, domain="example", memory_root=Path(workspace).resolve(),
                   authorize=authorize, provider=encoder, timeout=5.0)

# After constructing the normal application, before starting its request loop
reader = connect(app, app.context.app_config.workspace_dir, vocabulary_file,
                 session_grants, encoder)
try:
    start_service(app)
finally:
    reader.close()
```

The host supplies `app`, a trusted permission store, and its usual
`start_service` function. The synchronous callback must return a mapping such
as `{"session-one": {"message-id-a", "message-id-b"}}`, granting individual
user messages. Return an empty mapping to deny access. Do not construct
grants from search arguments or a note's reference to a conversation.
The optional encoder accepts a list of strings and returns one normalized
float32 vector of length 1024 per input. Use a separate instance for each
domain and implement `clear()` to discard cached vectors upon revocation.
Omitting the encoder selects the local embedding provider.

Only an indexed `daily/YYYY-MM-DD/*.md` note with front matter like the
following can establish a same-day link to a granted original.

```yaml
---
session_id: session-one
source_conversation: "[[session/dialog/session-one.jsonl]]"
---
```

The corresponding JSONL must contain a unique authorized message ID, role
`user`, timezone-aware `created_at` and plain text content. The host must
bind each ID to a known speaker. Files, memberships and permissions are
rechecked before delivery. Conflicting scope or speaker, missing grants,
future text, non-text messages, withdrawn material and redirected source
files cannot supply quotes. A change in the source during a read discards
the enhancement.

The existing HTTP search interface is unchanged. Unfiltered queries use the
normal TwinWake retrieval, preserve native memory, and can add sourced quotes
and a verified date within the combined 4500-token limit. Additional filters
keep native behavior. Inspect `response.metadata["d12p"]` when present for
status, active arm, semantic readiness, evidence checks and token counts.
A busy reader, expired deadline, unavailable weights or provider, or an
unverified source leaves the native answer unchanged. A bounded background
cold batch can finish after a deadline and serve a later request.

For rollback, call `reader.close()` and remove the startup hook before the next
launch. This restores the native job and clears adapter caches. It does not
write to the memory store. A caller-supplied provider remains caller-owned.

For separate trusted packet consumers, `enhance_packet(packet, provider=encoder)`
runs the baseline, source association and default reader in one short session.
Keep the returned audit local. The caller must check live permissions at its
own delivery boundary.
