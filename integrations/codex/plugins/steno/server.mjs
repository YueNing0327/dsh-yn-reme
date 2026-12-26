import { serveRegistry } from './runtime.mjs';
import { codexExtensions, registryFile } from './lib/bridge.mjs';

await serveRegistry({ file: registryFile(), extensions: codexExtensions });
