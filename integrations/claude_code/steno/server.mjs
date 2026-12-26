import { serveRegistry } from './runtime.mjs';

// STENO_REGISTRY and process.cwd() come from the host, never from a tool argument.
await serveRegistry();
