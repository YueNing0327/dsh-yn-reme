/**
 * Unified top-level acceptance test for @yuening0327/dsh-steno-plugin (Steno v3.2.0).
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
import { EventEmitter } from 'node:events';
import { fileURLToPath } from 'node:url';

import * as suite from '../index.mjs';

const root = fileURLToPath(new URL('..', import.meta.url));
let passed = 0;

async function runCheck(label, fn) {
  await fn();
  passed += 1;
  console.log(`[PASS] ${label}`);
}

await runCheck('identity: package.json and cordis.patch.yml use @yuening0327/dsh-steno-plugin@3.2.0', async () => {
  const pkg = JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'));
  const patch = readFileSync(path.join(root, 'cordis.patch.yml'), 'utf8');
  assert.equal(pkg.name, '@yuening0327/dsh-steno-plugin');
  assert.equal(pkg.version, '3.2.0');
  assert.equal(pkg.main, './index.mjs');
  assert.equal(pkg.exports['.'].import, './index.mjs');
  assert.equal(pkg.exports['./client'].default, './client.js');
  // Desktop rc.5 RowDetail renders metadata.description *instead of* the
  // summary slot. Keep the description in the README until these can coexist.
  assert.ok(!pkg.description, 'a static package description masks the live workspace summary');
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
    await suite.apply(ctx, { endpoint: 'http://127.0.0.1:26095' }, {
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
    const session = { id: 'registered', header: { cwd: tempHome } };
    const ctx = {
      sessions: new Map([[session.id, session]]),
      baseDir: path.join(tempHome, 'profile'),
      logger: { info() {}, warn() {}, error() {} },
      tools: {
        registered(name) { return registeredTools.get(name); },
        get() { assert.fail('Native executor unavailable during registration'); },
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
      { endpoint: 'http://127.0.0.1:26095', enableLegacyRemeAlias: true },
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
    assert.deepEqual([...registeredTools.keys()].sort(), [
      'reme_find', 'reme_hot', 'reme_list', 'reme_load', 'reme_search', 'reme_write',
    ]);
    const out = await registeredTools.get('reme_search').execute({ query: 'hello' }, { agent: { session } });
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
    await assert.rejects(suite.apply(ctx2, { endpoint: 'http://127.0.0.1:26095', enableLegacyRemeAlias: true }, {
      homeDir: tempHome,
      env: {},
      defineTool: (d) => d,
    }), /Duplicate Steno tool/);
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

await runCheck('lifecycle: autoStartBackend spawns managed backend and clean dispose stops it without touching user data', async () => {
  const tempHome = mkdtempSync(path.join(tmpdir(), 'steno-suite-lifecycle-'));
  const fs = await import('node:fs');
  try {
    const wsDir = path.join(tempHome, '.steno');
    const isWin = process.platform === 'win32';
    const fakeReme = path.join(wsDir, '.venv', isWin ? 'Scripts' : 'bin', isWin ? 'reme.exe' : 'reme');
    fs.mkdirSync(path.dirname(fakeReme), { recursive: true });
    fs.writeFileSync(fakeReme, 'stub', 'utf8');
    fs.writeFileSync(path.join(path.dirname(fakeReme), isWin ? 'python.exe' : 'python'), 'stub', 'utf8');
    const userNote = path.join(wsDir, 'digest', 'keep_me.md');
    fs.mkdirSync(path.dirname(userNote), { recursive: true });
    fs.writeFileSync(userNote, 'important user memory', 'utf8');

    let spawned = null;
    let killed = false;
    const cleanups = [];
    const ctx = {
      baseDir: path.join(tempHome, 'profile'),
      logger: { info() {}, warn() {}, error() {} },
      tools: { register: () => () => {}, has: () => false },
      effect(fn) {
        const stop = fn();
        if (typeof stop === 'function') cleanups.push(stop);
      },
      provide() {},
      on() {},
    };

    await suite.apply(
      ctx,
      { autoStartBackend: true, workspaceDir: wsDir },
      {
        homeDir: tempHome,
        env: {},
        defineTool: (d) => d,
        fetchImpl: async (url, init) => {
          assert.match(url, /health_check$/);
          assert.ok(init.headers['X-ReMe-API-Token'].length >= 32);
          return Response.json({ success: true, metadata: { health: { healthy: true } } });
        },
        spawnImpl(exe, args) {
          spawned = { exe, args };
          const worker = new EventEmitter();
          worker.pid = 999999;
          worker.stdout = new EventEmitter();
          worker.stdin = { end() {
            if (!killed) {
              killed = true;
              queueMicrotask(() => worker.emit('exit', 0));
            }
          } };
          setImmediate(() => worker.stdout.emit('data', 'STENO_LISTENING\n'));
          return worker;
        },
      },
    );

    assert.ok(spawned, 'expected managed backend to spawn');
    assert.equal(fs.existsSync(path.join(wsDir, 'steno-managed.pid')), true);

    for (const fn of cleanups) await fn();
    assert.equal(killed, true, 'expected dispose cleanup to stop managed backend');
    assert.equal(fs.existsSync(path.join(wsDir, 'steno-managed.pid')), false);
    assert.equal(fs.readFileSync(userNote, 'utf8'), 'important user memory');
  } finally {
    rmSync(tempHome, { force: true, recursive: true });
  }
});

console.log(`\nSummary: ${passed}/6 passed`);
