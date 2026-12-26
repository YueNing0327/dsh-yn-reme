# @steno/client-core

Node ESM, no installation or network needed for `npm test`. This is the canonical
source of the six model tools, their bilingual descriptions, validation, rendering,
authenticated HTTP client and workspace policy. Do not maintain a second set of tool
schemas in an adapter. Package the runtime files from this directory together
(`package.json` and root `*.mjs`); a staged copy is a build output, not source.

## Host boundaries

- **Desktop:** the host owns the session store, durable pins, backend lifecycle,
  queue, and prompt-assembly hooks. Use `matchSession` on a registered session,
  `authorizeRead` on an explicit grant and `executeTool` with a resolved space.
  Recheck the owner's pin and the target after the call. A panel selection is not
  a grant. The desktop planner is the only owner of managed endpoints.
- **Stdio:** `serveRegistry({file, cwd, legacy, extensions})` in `stdio.mjs` uses
  the trusted process cwd and a host-owned, absolute registry file. It neither
  starts a backend nor opens a queue. `serveStdio` is the transport-only API.
  Hooks use `openRegistry` against the same file and cwd as tools.
  Keep registry, tokens, locks and publication source outside model-writable memory.
- **External attachments:** supply a JSON document with a nonempty `spaces` array
  using the same external rows as the desktop. Each row needs `id`,
  `workspaceDirs` (authorized absolute roots), `managed: false`, `endpoint`
  (numeric loopback HTTP with port), `tokenFile`, `dataDir` and optionally
  `hotDir` (defaults to `dataDir/hot`). Use the effective, already-running
  endpoints, not a cache of possibly retired assignments. Each backend serves
  its own `dataDir/memory`; its control directory is `dataDir/control`.
  All consumers of a shared published pool must set `sharedHotDir: true`.
- A stdio connection pins the registry and instance token. Changed configuration
  or credentials require a reconnect. An unbound cwd, a redirected directory,
  an invalid binding, and failed authentication never choose another backend.
  Even a row named `default` needs a matching root in stdio. The desktop retains
  its first-run default for genuinely unbound sessions, not as fault recovery.
- Only `sharedReadSpaces: ["other-id"]` configured on the **owner** permits
  explicit `readSpace` on search, list, find and load. The owner must be healthy.
  This is directional; hot, changes, recording and external submissions cannot
  borrow it. `STENO_ENABLE_LEGACY_REME_ALIAS=1` selects replacement names at
  registration, never two sets of tools.

## Results and persistence

`getToolDefinitions(options)` returns the MCP tool array. `registry.call(name,args)`
returns `{isError, text, value}`. Only `text` is model-facing; it is the backend's
actual search answer (no second prompt or hot facts), literal file evidence,
or a JSON receipt. The host reports an error as an error, not an empty search.
Subqueries are 1–2 extra neutral checks; for multiple distinct queries, the
wire array includes the original question once at position zero.

Writes are local only. The server must implement `/write_create_only` and
`/load`. The client compares the authenticated readback with the local file,
including frontmatter and body. A verified duplicate returns `created:false`;
a different body at the same path or a previously receipted body at another
path is a conflict. The content and path leases serialize cooperating clients.
A `steno-content-*.ref` is a path hash, not authority to recreate a deleted
note. Never retry an ambiguous write blindly. `indexed` describes the creation
response, not a guarantee that a later search will retrieve the note. A
correction is a **new** note; link the old ID in `metadata.supersedes_ids`.

