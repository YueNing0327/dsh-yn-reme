/**
 * Unified top-level acceptance test for @yuening0327/dsh-steno-plugin (Steno v3.1.0).
 * Verifies product identity, UTF-8 no-BOM, zero hardcoded host paths, 6 steno_ tools,
 * read-only 5-space memory panel mounting, opt-in legacy reme_search alias (no duplicate),
 * and browser client.js module loader ID.
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import * as suite from '../index.mjs';

const root = fileURLToPath(new URL('..', import.meta.url));
let passed = 0;

async function runCheck(label, fn) {
  await fn();
  passed += 1;
  console.log(`[PASS] ${label}`);
}

await runCheck('identity: package.json and cordis.patch.yml use @yuening0327/dsh-steno-plugin@3.1.0', async () => {
  const pkg = JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'));
  const patch = readFileSync(path.join(root, 'cordis.patch.yml'), 'utf8');
  assert.equal(pkg.name, '@yuening0327/dsh-steno-plugin');
  assert.equal(pkg.version, '3.1.0');
  assert.equal(pkg.main, './index.mjs');
  assert.equal(pkg.exports['.'].import, './index.mjs');
  assert.equal(pkg.exports['./client'].default, './client.js');
  assert.equal(pkg.dsh.bundle.patch, './cordis.patch.yml');
  assert.equal(pkg.repository.url, 'git+https://github.com/YueNing0327/dsh-yn-steno.git');
  assert.equal(pkg.repository.directory, 'integrations/dsh');
  assert.doesNotMatch(JSON.stringify(pkg), /@agentscope-ai\/reme-dsh-plugin/);
  assert.doesNotMatch(JSON.stringify(pkg), /agentscope-ai\/ReMe\.git/);
  assert.match(patch, /name: "@yuening0327\/dsh-steno-plugin"/);
  assert.match(patch, /stenoMemory: true/);
  assert.doesNotMatch(patch, /@agentscope-ai\/reme-dsh-plugin/);
});

await runCheck('hygiene: zero UTF-8 BOM and zero hardcoded host paths in top-level release files', async () => {
  const files = [
    'package.json',
    'cordis.patch.yml',
    'index.mjs',
    'client.js',
    'scripts/bootstrap.ps1',
    'scripts/bootstrap.sh',
    'scripts/verify-pack.mjs',
  ];
  const hostPathRe = /(?:^|[^A-Za-z])(?:[Ff]:[\\/]|C:[\\/]Users[\\/]1\b)/;
  for (const rel of files) {
    const abs = path.join(root, rel);
    const bytes = readFileSync(abs);
    assert.ok(
      !(bytes.length >= 3 && bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf),
      `UTF-8 BOM detected in ${rel}`,
    );
    const text = bytes.toString('utf8');
    assert.equal(hostPathRe.test(text), false, `Hardcoded host path found in ${rel}`);
  }
});

await runCheck('unified apply: registers 6 steno_ tools, mounts read-only memory panel, omits reme_search by default', async () => {
  const tempHome = mkdtempSync(path.join(tmpdir(), 'steno-suite-home-'));
  try {
    const registeredTools = new Map();
    const provided = new Map();
    const ctx = {
      baseDir: path.join(tempHome, 'profile'),
      logger: { info() {}, warn() {}, error() {} },
      tools: {
        register(tool) {
          registeredTools.set(tool.name, tool);
          return () => registeredTools.delete(tool.name);
        },
        has(name) {
          return registeredTools.has(name);
        },
      },
      effect(fn) {
        fn();
      },
      provide(key, val) {
        provided.set(key, val);
      },
      on() {},
    };
    await suite.apply(ctx, { endpoint: 'http://127.0.0.1:3457' }, {
      homeDir: tempHome,
      env: {},
      defineTool: (d) => d,
      fetchImpl: async () => new Response(JSON.stringify({ success: true, answer: 'ok' }), { status: 200 }),
    });
    const names = [...registeredTools.keys()].sort();
    assert.deepEqual(names, [
      'steno_find',
      'steno_hot',
      'steno_list',
      'steno_load',
      'steno_search',
      'steno_write',
    ]);
    assert.equal(registeredTools.has('reme_search'), false);
    assert.ok(provided.has('stenoMemory'));
  } finally {
    rmSync(tempHome, { force: true, recursive: true });
  }
});

await runCheck('legacy compatibility: opt-in enableLegacyRemeAlias forwards to Steno v3 and never duplicates existing tool', async () => {
  const tempHome = mkdtempSync(path.join(tmpdir(), 'steno-suite-legacy-'));
  try {
    const registeredTools = new Map();
    const searchCalls = [];
    const ctx = {
      baseDir: path.join(tempHome, 'profile'),
      logger: { info() {}, warn() {}, error() {} },
      tools: {
        register(tool) {
          registeredTools.set(tool.name, tool);
          return () => registeredTools.delete(tool.name);
        },
        has(name) {
          return registeredTools.has(name);
        },
      },
      effect(fn) {
        fn();
      },
      provide() {},
      on() {},
    };
    await suite.apply(
      ctx,
      { endpoint: 'http://127.0.0.1:3457', enableLegacyRemeAlias: true },
      {
        homeDir: tempHome,
        env: {},
        defineTool: (d) => d,
        client: {
          async search(query, opts) {
            searchCalls.push({ query, opts });
            return { ok: true, answer: 'steno-v3-recalled' };
          },
        },
      },
    );
    assert.equal(registeredTools.has('reme_search'), true);
    const out = await registeredTools.get('reme_search').execute({ query: 'hello' }, {});
    assert.equal(out, 'steno-v3-recalled');
    assert.equal(searchCalls.length, 1);

    // Pre-existing reme_search must NOT be overwritten
    const preExisting = { name: 'reme_search', marker: 'host-owned' };
    const ctx2Tools = new Map([['reme_search', preExisting]]);
    const ctx2 = {
      baseDir: path.join(tempHome, 'profile2'),
      logger: { info() {}, warn() {}, error() {} },
      tools: {
        register(tool) {
          ctx2Tools.set(tool.name, tool);
          return () => {};
        },
        has(name) {
          return ctx2Tools.has(name);
        },
      },
      effect(fn) {
        fn();
      },
      provide() {},
      on() {},
    };
    await suite.apply(ctx2, { enableLegacyRemeAlias: true }, {
      homeDir: tempHome,
      env: {},
      defineTool: (d) => d,
    });
    assert.equal(ctx2Tools.get('reme_search').marker, 'host-owned');
  } finally {
    rmSync(tempHome, { force: true, recursive: true });
  }
});

await runCheck('client.js: registers @yuening0327/dsh-steno-plugin in window.__ModuleLoader__', async () => {
  const code = readFileSync(path.join(root, 'client.js'), 'utf8');
  let loaded = null;
  vm.runInNewContext(code, {
    window: {
      __ModuleLoader__: {
        load(entry) {
          loaded = entry;
        },
      },
    },
    document: { head: { appendChild() {} }, createElement: () => ({ dataset: {}, remove() {} }) },
  });
  assert.ok(loaded, 'client.js did not invoke window.__ModuleLoader__.load');
  assert.equal(loaded.id, '@yuening0327/dsh-steno-plugin');
  assert.equal(typeof loaded.factory, 'function');
});

console.log(`\nSummary: ${passed}/5 passed`);
