import { mkdirSync, readFileSync, writeFileSync, copyFileSync } from "node:fs";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { join } from "node:path";

const pluginDir = process.env.REME_PLUGIN_DIR
  || join(process.env.USERPROFILE, ".dsh", "profiles", "desktop", "node_modules", "@agentscope-ai", "reme-dsh-plugin");
const gatewayPath = join(pluginDir, "dist", "status-gateway.js");
const source = readFileSync(gatewayPath, "utf8");

// The real gateway imports the host protocol package, which is not on the
// standalone test path. Swap in a stub with the same surface.
assert.ok(source.includes('Remote("search")'), "gateway is patched (run scripts/patch-gateway.ps1 first)");
assert.ok(source.includes("status-gateway.js.map"), "expected build output");

const patched = source.replace(
  /import \{ Remote, TypertRemoteService \} from "@deepseek-ai\/dsh-typert-protocol";/,
  'import { Remote, TypertRemoteService } from "./stub-typert.mjs";'
);
assert.ok(patched !== source, "import rewritten");

const tmpDir = new URL("./.tmp/", import.meta.url);
mkdirSync(tmpDir, { recursive: true });
const tmpFile = new URL("./.tmp/status-gateway.mjs", import.meta.url);
writeFileSync(tmpFile, patched);
copyFileSync(new URL("./stub-typert.mjs", import.meta.url), new URL("./.tmp/stub-typert.mjs", import.meta.url));

const mod = await import(tmpFile.href);
const Gateway = mod.default;

const calls = [];
const client = {
  search: async (query, options) => {
    calls.push([query, options]);
    return { ok: true, status: 200, answer: "found: " + query, metadata: {} };
  },
};
const gateway = new Gateway({ remeMemory: { client } });

const result = await gateway.search({ query: "dsh 侧栏", limit: 3 });
assert.equal(result.ok, true);
assert.equal(result.answer, "found: dsh 侧栏");
assert.deepEqual(calls, [["dsh 侧栏", { limit: 3, minScore: undefined }]]);

const bare = await gateway.search("plain");
assert.equal(bare.ok, true);
assert.deepEqual(calls[1], ["plain", { limit: 20, minScore: undefined }]);

const missing = await new Gateway({ remeMemory: {} }).search({ query: "x" });
assert.equal(missing.ok, false);

console.log("gateway.test ok: search forwards to remeMemory.client.search with", JSON.stringify(calls));
