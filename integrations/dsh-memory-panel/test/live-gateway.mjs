// Run with the installed Electron executable and ELECTRON_RUN_AS_NODE=1.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { homedir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [desktopRoot, profile, gatewayRoot, panelFile] = process.argv.slice(2);
assert.ok(desktopRoot && profile && gatewayRoot && panelFile, "pass desktop root, profile, gateway package, panel client");
const dist = join(profile, "node_modules/@agentscope-ai/reme-dsh-plugin/dist");
const hostRequire = createRequire(join(desktopRoot, "package.json"));
const imports = new Map(["@deepseek-ai/dsh-typert-protocol", "@deepseek-ai/schemastery"].map(
  name => [name, hostRequire.resolve(name)],
));
registerHooks({
  resolve(specifier, context, nextResolve) {
    const resolved = imports.get(specifier);
    return nextResolve(resolved && !context.conditions.includes("require") ? pathToFileURL(resolved).href : resolved ?? specifier, context);
  },
});

const load = (path) => import(pathToFileURL(path).href);
const { Context } = hostRequire("@deepseek-ai/cordis");
const { remoteMethods } = hostRequire("@deepseek-ai/dsh-typert-protocol");
const { parse } = hostRequire("yaml");
const { resolveConfig } = await load(join(dist, "config.js"));
const { ReMeClient } = await load(join(dist, "reme/client.js"));
const { default: Gateway } = await load(join(gatewayRoot, "dist/status-gateway.js"));
const entry = parse(readFileSync(join(profile, "cordis.patch.yml"), "utf8")).find(row => row.id === "reme-memory");
assert.ok(entry && !Object.hasOwn(entry.config, "authToken"), "desktop profile lacks an inline authToken");
const config = resolveConfig(entry.config);
assert.equal(config.endpoint, "http://127.0.0.1:3457");
assert.ok(config.authToken === "", "configured token is empty");
const client = new ReMeClient(() => config);
const ctx = new Context();
ctx.provide("remeMemory", { client, snapshot: () => ({ phase: "test" }) });
await ctx.plugin(Gateway);
const gateway = ctx.get("remeStatus");
assert.ok(gateway, "real Cordis gateway registered");
const methods = remoteMethods(gateway.typertRemote.service);
for (const name of ["runtime", "list", "load", "search"]) {
  assert.ok(methods.some(method => method.method === name), "Remote decorator registered: " + name);
}

const nativeFetch = globalThis.fetch;
const observations = [];
const expectedToken = readFileSync(join(homedir(), ".dsh/reme-desktop/control/instance-token"), "utf8").trim();
assert.ok(expectedToken, "instance-token available on host");
let stubWrite = false;
globalThis.fetch = async (url, init) => {
  const target = new URL(url);
  const job = target.pathname.slice(1);
  assert.equal(target.origin, config.endpoint);
  assert.equal(init.method, "POST");
  const matchesToken = new Headers(init.headers).get("X-ReMe-API-Token") === expectedToken;
  const response = stubWrite
    ? new Response(JSON.stringify({ success: true }), { status: 200 })
    : await nativeFetch(url, init);
  observations.push({ job, matchesToken, status: response.status, stubbed: stubWrite });
  return response;
};

try {
  const list = await gateway.list();
  assert.ok(list.ok && list.status === 200 && list.files.length > 0, "nonempty HTTP 200 list");
  const sample = list.files.find(path => /^daily\/\d{4}-\d{2}-\d{2}\.md$/.test(path)) ?? list.files[0];
  const file = await gateway.load({ path: sample });
  assert.ok(file.ok && file.status === 200 && file.content.length > 0, "nonempty HTTP 200 load");
  const search = await gateway.search({ query: "DSH", limit: 3 });
  assert.ok(search.ok && search.status === 200 && typeof search.answer === "string" && search.answer.length > 0, "nonempty HTTP 200 search");
  assert.deepEqual(observations, ["list", "load", "search"].map(job => ({ job, matchesToken: true, status: 200, stubbed: false })));
  assert.equal((await gateway.load({ path: "../outside.md" })).ok, false);
  assert.equal((await gateway.load({ path: "/outside.md" })).ok, false);
  assert.equal((await gateway.load({ path: "notes/private.env" })).ok, false);
  assert.equal(observations.length, 3, "invalid paths rejected before touching ReMe");
  for (const result of [list, file, search]) {
    assert.ok(!JSON.stringify(result).includes(expectedToken), "RPC response excludes the credential");
  }

  stubWrite = true;
  const simulated = await client.autoMemory([], "verify-headers-no-live-write", { endpoint: config.endpoint });
  assert.ok(simulated.ok);
  assert.deepEqual(observations[3], { job: "auto_memory", matchesToken: true, status: 200, stubbed: true });

  const panel = readFileSync(panelFile, "utf8");
  assert.ok(!/\bfetch\s*\(|authToken|X-ReMe-API-Token|127\.0\.0\.1|3457/.test(panel), "panel has no direct HTTP or credential use");
  assert.ok(!panel.includes(expectedToken), "panel excludes the credential");
  console.log(JSON.stringify({
    namespace: gateway.typertRemote.namespace,
    remotes: methods.map(method => method.method).sort(),
    live: observations.slice(0, 3),
    listFiles: list.files.length,
    loadChars: file.content.length,
    searchChars: search.answer.length,
    autoMemoryHeaderOnly: { matchesToken: observations[3].matchesToken, stubbed: true },
    invalidLoadsBlocked: 3,
  }));
} finally {
  globalThis.fetch = nativeFetch;
}
