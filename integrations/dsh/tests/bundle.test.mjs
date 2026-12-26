import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import test from "node:test";
import vm from "node:vm";
import semver from "semver";

test("declares one installable DeepSeek Harness plugin", async () => {
  const manifest = JSON.parse(
    await readFile(new URL("../package.json", import.meta.url), "utf8"),
  );
  const patch = await readFile(
    new URL("../cordis.patch.yml", import.meta.url),
    "utf8",
  );
  assert.equal(manifest.name, "@yuening0327/dsh-steno-plugin");
  assert.equal(manifest.main, "./index.mjs");
  assert.equal(manifest.exports["."].import, manifest.main);
  assert.equal(manifest.exports["./client"].default, "./client.js");
  assert.equal(manifest.dsh.client.platform, "web");
  assert.equal(manifest.dsh.bundle.patch, "./cordis.patch.yml");
  assert.equal(manifest.dependencies, undefined);
  for (const dependency of [
    "@deepseek-ai/cordis",
    "@deepseek-ai/schemastery",
    "@deepseek-ai/dsh-client-ui-primitives",
    "@deepseek-ai/dsh-llm",
    "@deepseek-ai/dsh-tools",
    "@deepseek-ai/dsh-typert-protocol",
  ]) {
    // The install gate must not become a list of tested host versions. The
    // package matrix actually installs and loads the supported prereleases.
    assert.equal(manifest.peerDependencies[dependency], "*");
    assert.equal(manifest.peerDependenciesMeta[dependency]?.optional, true);
    const pin = manifest.devDependencies[dependency];
    assert.ok(
      semver.satisfies(pin, manifest.peerDependencies[dependency], {
        includePrerelease: true,
      }),
    );
  }
  assert.equal(manifest.peerDependencies.openclaw, undefined);
  assert.match(patch, /stenoMemory: true/);
  assert.match(patch, /id: steno-memory-scope[\s\S]*id: steno-memory\r?\n/);
  assert.doesNotMatch(patch, /id: reme-memory-runtime/);
  assert.doesNotMatch(patch, /@agentscope-ai\/reme\/dsh/);
  assert.equal(
    patch.match(/name: "@yuening0327\/dsh-steno-plugin"/g)?.length,
    1,
  );
  assert.match(patch, /spaces: \[\]/);
  assert.doesNotMatch(patch, /^\s*endpoint:/m);
  assert.doesNotMatch(patch, /@agentscope-ai\/reme-dsh-plugin/);
  assert.doesNotMatch(patch, /reme-memory-client/);
});

test("builds the legacy ReMe settings card separately", async () => {
  const bundle = await readFile(
    new URL("../dist/client.js", import.meta.url),
    "utf8",
  );
  const statusPage = await readFile(
    new URL("../src/client/status-page.tsx", import.meta.url),
    "utf8",
  );
  assert.match(bundle, /window\.__ModuleLoader__\.load/);
  assert.match(bundle, /id: "@yuening0327\/dsh-steno-plugin"/);
  assert.match(bundle, /plugins\.row\.config/);
  assert.match(bundle, /reme-status/);
  assert.match(bundle, /Personal Knowledge Base/);
  assert.match(statusPage, /个人知识库/);
  assert.match(bundle, /health_check/);
  // The settings card stages its drafts with DSH's own form model, shipped by
  // the primitives package this bundle keeps external.
  assert.match(
    bundle,
    /require\("@deepseek-ai\/dsh-client-ui-primitives"\)/,
    "the client bundle resolves the primitives package at runtime",
  );
  assert.match(bundle, /SettingsFormModel/);
});

test("registers configuration on the ReMe bundle row", async () => {
  const bundle = await readFile(
    new URL("../dist/client.js", import.meta.url),
    "utf8",
  );
  let module;
  const document = {
    head: { appendChild() {} },
    createElement() {
      return { dataset: {}, remove() {} };
    },
  };
  vm.runInNewContext(bundle, {
    document,
    window: {
      __ModuleLoader__: {
        load(value) {
          module = value;
        },
      },
    },
  });
  const nodeRequire = createRequire(import.meta.url);
  const client = module.factory((name) =>
    name === "@deepseek-ai/dsh-client-ui-primitives" ? {} : nodeRequire(name),
  );
  const registrations = [];
  const ctx = {
    locale: {
      bind() {
        return (key) => (key === "title" ? "ReMe Memory" : key);
      },
      register() {
        return () => {};
      },
    },
    configForms: {
      get() {
        return {};
      },
      whileServed(_namespaces, register) {
        return register();
      },
    },
    slots: {
      inject(_name, register) {
        return register();
      },
      register(options) {
        registrations.push(options);
        return () => {};
      },
    },
    get() {
      return { rpc: {} };
    },
    effect(execute) {
      return execute();
    },
  };
  client.apply(ctx);
  const item = registrations.find(
    (options) => options.name === "plugins.row.config",
  );
  assert.equal(item.key, "@agentscope-ai/reme-dsh-plugin#reme-memory");
  assert.equal(item.label(), "ReMe Memory");
});
