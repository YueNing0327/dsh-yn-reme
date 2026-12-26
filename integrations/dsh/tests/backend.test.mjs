import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { startBackend } from '../plugins/dsh-steno-plugin/package/lib/backend.mjs';

function fixture(t) {
  const rootDir = mkdtempSync(join(tmpdir(), 'steno-backend-'));
  t.after(() => rmSync(rootDir, { recursive: true, force: true }));
  const calls = [];
  const deps = {
    rootDir, homeDir: rootDir, env: { STENO_PYTHON: process.execPath },
    spawnImpl(exe, args, options) {
      const child = new EventEmitter();
      const call = { exe, args, options, child, stopped: false };
      calls.push(call);
      child.pid = 9000000 + calls.length;
      child.stdout = new EventEmitter();
      child.stdin = { end() {
        if (!call.stopped) {
          call.stopped = true;
          child.emit('exit', 0);
        }
      } };
      setImmediate(() => {
        child.stdout.emit('data', Buffer.from('STENO_LIS'));
        child.stdout.emit('data', Buffer.from('TENING\r\n'));
      });
      return child;
    },
    async fetchImpl(url, request) {
      const call = calls.find(item => JSON.parse(item.args.at(-1)).port === Number(new URL(url).port));
      call.probe = request;
      return Response.json({ success: true, metadata: { health: { healthy: true } } });
    },
  };
  const make = (id, port) => {
    const dataDir = join(rootDir, 'spaces', id);
    mkdirSync(join(dataDir, 'control'), { recursive: true });
    const tokenFile = join(dataDir, 'control', 'instance-token');
    writeFileSync(tokenFile, randomBytes(32).toString('hex'));
    return { id, managed: true, tokenFile, endpoint: 'http://127.0.0.1:' + port, dataDir };
  };
  return { a: make('alpha', 41708), b: make('beta', 47568), deps, calls };
}

test('workers share only Python/model cache; use independent auth, index roots and dream cron', async t => {
  const { a, b, deps, calls } = fixture(t);
  const stale = join(a.dataDir, 'steno-managed.pid');
  writeFileSync(stale, String(process.pid));
  const handles = await Promise.all([
    startBackend(a, deps), startBackend({ ...b, autoDreamEnabled: true, dreamCron: '5 6 * * *' }, deps),
  ]);
  t.after(() => Promise.all(handles.map(handle => handle.dispose())));
  assert.equal(calls.length, 2);
  const [first, second] = calls;
  assert.equal(readFileSync(stale, 'utf8').trim(), String(handles[0].pid));
  for (const { exe, args, options, probe } of calls) {
    assert.equal(exe, process.execPath);
    assert.equal(options.windowsHide, true);
    assert.ok(args.includes('-I') && args.includes('-B'));
    assert.ok(!args.join(' ').includes(options.env.REME_API_TOKEN));
    assert.equal(probe.headers['X-ReMe-API-Token'], options.env.REME_API_TOKEN);
    assert.equal(probe.redirect, 'error');
    assert.equal(options.env.HF_HUB_OFFLINE, '1');
    assert.equal(JSON.parse(args.at(-1)).workspace, join(options.cwd, 'memory'));
  }
  assert.notEqual(first.options.cwd, second.options.cwd);
  assert.notEqual(first.options.env.REME_API_TOKEN, second.options.env.REME_API_TOKEN);
  assert.equal(first.options.env.STENO_MODEL_CACHE_DIR, second.options.env.STENO_MODEL_CACHE_DIR);
  assert.equal(JSON.parse(first.args.at(-1)).autoDreamEnabled, false);
  assert.equal(JSON.parse(second.args.at(-1)).dreamCron, '5 6 * * *');
  await handles[1].dispose();
  assert.throws(() => handles[1].assertRunning(), /not running/);
  handles[0].assertRunning();
  assert.equal(first.stopped, false);
  assert.equal(existsSync(join(b.dataDir, 'steno-managed.pid')), false);
});

test('refuses unmanaged or non-loopback startup before invoking Python', async t => {
  const { a, deps, calls } = fixture(t);
  await assert.rejects(startBackend({ ...a, managed: false }, deps), /loopback/);
  await assert.rejects(startBackend({ ...a, endpoint: 'http://0.0.0.0:41888' }, deps), /loopback/);
  await assert.rejects(startBackend(a, { ...deps, env: { STENO_PYTHON: 'not-absolute' } }), /absolute/);
  assert.equal(calls.length, 0);
});

test('auth failure, unhealthy response and cancelled startup reap only the owned child', async t => {
  const { a, deps, calls } = fixture(t);
  deps.fetchImpl = async () => new Response('invalid', { status: 401 });
  await assert.rejects(startBackend(a, deps), /401/);
  deps.fetchImpl = async () => Response.json({ success: true, metadata: { health: { healthy: false } } });
  await assert.rejects(startBackend(a, deps), /Unhealthy/);
  const controller = new AbortController();
  deps.fetchImpl = async () => {
    controller.abort(new Error('host stopping'));
    throw new Error('network unavailable');
  };
  await assert.rejects(startBackend(a, { ...deps, signal: controller.signal }), /host stopping/);
  assert.equal(calls.length, 3);
  assert.ok(calls.every(call => call.stopped));
  assert.equal(existsSync(join(a.dataDir, 'steno-managed.pid')), false);
});
