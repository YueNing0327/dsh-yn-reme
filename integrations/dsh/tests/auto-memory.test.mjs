import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import {
  existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Context } from '@deepseek-ai/cordis';
import { SessionStore } from '@deepseek-ai/dsh-session';
import { createAssistantMessage, createUserMessage } from '@deepseek-ai/dsh-llm';
import { createAutoMemory } from '../plugins/dsh-steno-plugin/package/lib/auto-memory.mjs';
import { createHostModel } from '../plugins/dsh-steno-plugin/package/lib/host-model-bridge.mjs';
import { publicStatus } from '../plugins/dsh-steno-plugin/package/lib/workspace-view.mjs';

const moment = Date.parse('2026-10-20T14:00:00Z');
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function fixture(t, overrides = {}) {
  const home = mkdtempSync(join(tmpdir(), 'steno-autotest-'));
  const requests = [];
  const errors = [];
  const writers = [];
  const space = {
    id: 'project', dataDir: home, endpoint: 'http://127.0.0.1:31001', tokenFile: join(home, 'token'),
    timezone: 'Asia/Shanghai', autoMemoryEnabled: true, autoMemoryInterval: 1,
    requestTimeoutMs: 30000, autoMemoryRetryMs: 30000,
    check: async () => {},
    ...overrides,
  };
  let send = async () => ({ ok: true });
  space.client = {
    async request(job, payload, target, timeout, signal) {
      requests.push({ job, payload, target, timeout, signal });
      return send(payload, signal);
    },
  };
  const directory = join(home, 'queue');
  function files() {
    return readdirSync(directory).filter(name => name.endsWith('.json')).map(name => join(directory, name));
  }
  function start(env = {}) {
    const writer = createAutoMemory(space, { logger: { error: text => errors.push(text) }, env });
    writers.push(writer);
    return writer;
  }
  t.after(async () => {
    for (const writer of writers) await writer.dispose();
    rmSync(home, { recursive: true, force: true, maxRetries: 8, retryDelay: 50 });
  });
  return { space, requests, errors, start, files, directory, onSend: fn => { send = fn; } };
}

function turn(writer, session, text, { source = 'user', reason = 'completed', time = moment, n = 1 } = {}) {
  let seq = n * 10;
  const event = (type, data) => writer.capture(session, { type, data, seq: seq++, time });
  event('turn/start', { turn: n });
  event('user/message', { source: { kind: source }, content: text });
  event('user/message', { source: { kind: 'plugin' }, content: 'private-injection' });
  event('tool/result', { content: 'private-result' });
  event('assistant/message', {
    message: { content: [{ type: 'reasoning', text: 'private-reasoning' }, { type: 'text', text: 'reply' }] },
  });
  return event('turn/end', { turn: n, reason: { kind: reason } });
}

test('real Cordis SessionStore emits the accepted DSH message shapes synchronously', async t => {
  const f = fixture(t);
  const writer = f.start();
  const ctx = new Context();
  try {
    await ctx.plugin(SessionStore);
    const session = ctx.sessions.create(undefined, { meta: { cwd: f.space.dataDir } });
    assert.equal(session, ctx.sessions.get(session.id));
    ctx.on('session/event', (source, event) => writer.capture(source, event));
    session.append('turn/start', { turn: 0 });
    session.append('user/message', createUserMessage({
      source: { kind: 'user' }, content: [{ type: 'text', text: 'direct' }],
    }), { surfaceOp: 'append' });
    session.append('assistant/message', {
      turn: 0, step: 0, stream: [],
      message: createAssistantMessage({ content: [{ type: 'text', text: 'reply' }] }),
    }, { surfaceOp: 'append' });
    session.append('turn/end', { turn: 0, reason: { kind: 'completed' } });
    assert.equal(f.files().length, 1);
    assert.equal(f.requests.length, 0);
    await writer.flush();
    assert.equal(f.requests.length, 1);
    assert.deepEqual(f.requests[0].payload.messages.map(item => item.content[0].text), ['direct', 'reply']);
  } finally {
    await ctx.fiber.dispose();
  }
});

test('complete user turns only; persist partial batches and send at the interval', async t => {
  const f = fixture(t, { autoMemoryInterval: 2 });
  const writer = f.start();
  const session = { id: 'private-id' };
  await turn(writer, session, 'private', { source: 'plugin' });
  await turn(writer, session, 'private', { reason: 'aborted' });
  assert.equal(writer.status().queuedTurns, 0);
  await turn(writer, session, 'first');
  assert.equal(writer.status().queuedTurns, 1);
  const [record] = f.files();
  const partial = readFileSync(record, 'utf8');
  assert.match(partial, /first/);
  assert.doesNotMatch(partial, /private|token|http:/);
  assert.equal(f.requests.length, 0);
  const result = await turn(writer, session, 'second', { n: 2, reason: 'max-tokens' });
  assert.equal(result.ok, true);
  assert.equal(f.requests.length, 1);
  const [{ target, timeout, job, payload }] = f.requests;
  assert.equal(target, f.space);
  assert.equal(timeout, f.space.requestTimeoutMs);
  assert.equal(job, 'auto_memory');
  assert.match(payload.session_id, /^dsh-[0-9a-f]{24}$/);
  assert.equal(payload.request_id, JSON.parse(partial).id);
  assert.deepEqual(payload.messages.map(item => item.content[0].text), ['first', 'reply', 'second', 'reply']);
  assert.equal(payload.date, '2026-10-20');
  assert.equal(writer.status().delivered, 1);
  assert.deepEqual(f.files(), []);
});

test('independent switches, day boundaries, and host session object identity', async t => {
  const a = fixture(t, { autoMemoryInterval: 2 });
  const b = fixture(t, { id: 'second', autoMemoryEnabled: false, endpoint: 'http://127.0.0.1:31002' });
  const [first, second] = [a.start(), b.start()];
  const session = { id: 'same-session' };
  first.capture(session, { type: 'turn/start' });
  first.capture(session, { type: 'user/message', data: { source: { kind: 'user' }, content: 'not-admitted' } });
  first.capture({ ...session }, { type: 'assistant/message', data: { message: { content: 'reply' } } });
  await first.capture(session, { type: 'turn/end', data: { reason: { kind: 'completed' } } });
  assert.equal(first.status().queuedTurns, 0);
  await turn(first, session, 'day-one');
  await turn(first, session, 'day-two', { n: 2, time: moment + 3 * 3600000 });
  await turn(second, session, 'disabled');
  assert.equal(a.requests.length, 1);
  assert.equal(first.status().queuedTurns, 1);
  await first.flush();
  await second.flush();
  assert.deepEqual(a.requests.map(item => item.payload.date), ['2026-10-20', '2026-10-21']);
  assert.equal(b.requests.length, 0);
  assert.equal(existsSync(b.directory), false);
  assert.doesNotMatch(JSON.stringify(a.requests), /disabled|not-admitted/);
});

test('failed partial probe remains durable; disabling suspends recovery, re-enabling drains it', async t => {
  const f = fixture(t, { autoMemoryInterval: 3, check: async () => { throw new Error('PRIVATE'); } });
  const first = f.start();
  const result = await turn(first, { id: 's' }, 'queued');
  assert.equal(result.ok, false);
  assert.match(result.error, /project.*unavailable/);
  const [record] = f.files();
  const partial = readFileSync(record);
  await first.dispose();
  f.space.autoMemoryEnabled = false;
  const disabled = f.start();
  await turn(disabled, { id: 's' }, 'SKIP');
  await disabled.dispose();
  assert.deepEqual(readFileSync(record), partial);
  assert.equal(f.requests.length, 0);
  f.space.autoMemoryEnabled = true;
  const recovered = f.start();
  assert.equal((await recovered.flush()).ok, true);
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].payload.messages[0].content[0].text, 'queued');
  assert.doesNotMatch(JSON.stringify(f.errors), /PRIVATE/);
});

test('401 never changes destination; no retry storm, durable request id after restart', async t => {
  const f = fixture(t);
  f.onSend(async () => ({ ok: false, status: 401, error: 'PRIVATE' }));
  const first = f.start();
  const session = { id: 'outage' };
  const result = await turn(first, session, 'one');
  assert.equal(result.ok, false);
  assert.match(result.error, /project.*authentication.*401/);
  assert.equal(first.status().lastError, 'authentication failed (HTTP 401)');
  assert.equal(first.status().autoMemoryState, 'delivery_failed');
  assert.equal((await turn(first, session, 'two', { n: 2 })).ok, false);
  assert.equal(f.requests.length, 1);
  assert.equal(first.status().queuedTurns, 2);
  assert.doesNotMatch(JSON.stringify([f.errors, first.status()]), /PRIVATE/);
  await first.dispose();
  f.onSend(async () => ({ ok: true }));
  const second = f.start();
  await second.flush();
  assert.equal(f.requests.length, 3);
  assert.deepEqual(f.requests[0].payload, f.requests[1].payload);
  assert.equal(f.requests[2].payload.messages[0].content[0].text, 'two');
  assert.equal(second.status().queuedTurns, 0);
});

test('network timeout retries automatically on this writer only; stable payload', { timeout: 5000 }, async t => {
  const f = fixture(t, { autoMemoryRetryMs: 20 });
  const retried = deferred();
  f.onSend(async () => {
    if (f.requests.length === 1) throw new Error('PRIVATE');
    retried.resolve();
    return { ok: true };
  });
  const writer = f.start();
  const result = await turn(writer, { id: 's' }, 'queued');
  assert.equal(result.ok, false);
  assert.match(result.error, /project.*timed out/);
  const keepAlive = setTimeout(() => {}, 4000);
  t.after(() => clearTimeout(keepAlive));
  await retried.promise;
  await writer.flush();
  assert.equal(f.requests.length, 2);
  assert.deepEqual(f.requests[1].payload, f.requests[0].payload);
  assert.equal(writer.status().queuedTurns, 0);
  assert.equal(writer.status().lastError, null);
  assert.equal(writer.status().autoMemoryState, 'running');
});

test('a rejected payload blocks only that session, while another session drains', async t => {
  const f = fixture(t);
  f.onSend(async payload => payload.messages[0].content[0].text === 'bad'
    ? { ok: false, status: 413 } : { ok: true });
  const writer = f.start();
  const session = { id: 'blocked' };
  await turn(writer, session, 'bad');
  await turn(writer, session, 'later');
  await turn(writer, { id: 'independent' }, 'good');
  assert.deepEqual(f.requests.map(item => item.payload.messages[0].content[0].text), ['bad', 'good']);
  assert.equal(writer.status().queuedTurns, 2);
  assert.equal(writer.status().delivered, 1);
});

test('an unbindable host turn is quarantined without blocking this session or replaying on restart', async t => {
  const f = fixture(t, { managed: true });
  const route = { provider: 'other', model: 'example' };
  const sessions = ['PRIVATE-one', 'PRIVATE-two'].map(id => ({
    id, header: { cwd: f.space.dataDir }, requestHeader: () => ({ config: route }), requestContext: () => route,
  }));
  const services = {
    llm: {
      listProviders: () => [{ id: 'deepseek-account', name: 'DeepSeek Account' }],
      prepareCall: () => assert.fail('No model calls'),
    },
    deepseekAccount: {
      getState: async () => ({ status: 'credential-stored', links: { usageUrl: 'https://fixture.invalid/' } }),
      getDeviceIdentity: async () => ({ userId: 'PRIVATE-account' }),
    },
  };
  const hostModel = createHostModel({
    on: () => () => {}, get: key => services[key],
    sessions: { list: () => sessions, get: id => sessions.find(item => item.id === id) },
  }, f.space);
  await hostModel.ready;
  t.after(() => hostModel.dispose());
  f.space.backend = { hostModel, llmConfigured: true };
  const first = f.start();
  const bad = await turn(first, sessions[0], 'PRIVATE-unsupported');
  route.provider = 'deepseek-account';
  await turn(first, sessions[0], 'now-valid', { n: 2 });
  await turn(first, sessions[1], 'other-session-control');
  const before = first.status();
  await first.dispose();
  const restored = f.start();
  await restored.flush();
  await turn(restored, sessions[0], 'valid-after-reopen', { n: 3 });
  const after = restored.status();
  assert.deepEqual({
    pending: [before.pendingCount, after.pendingCount],
    sent: f.requests.map(r => [r.target.id, r.payload.messages[0].content[0].text]),
  }, {
    pending: [0, 0],
    sent: [['project', 'now-valid'], ['project', 'other-session-control'], ['project', 'valid-after-reopen']],
  });
  assert.equal(bad.ok, false);
  assert.equal(before.delivered, 2);
  assert.equal(after.delivered, 1);
  assert.equal(after.quarantinedBatches, 1);
  assert.equal(publicStatus({ ...f.space, writer: restored }).quarantinedCount, 1);
  assert.equal((await turn(restored, sessions[0], 'PRIVATE-unsupported')).duplicate, true);
  assert.equal(f.requests.length, 3);
  assert.equal(readFileSync(join(f.directory, 'accepted.turns'), 'utf8').trim().split('\n').length, 3);
  const [record] = f.files();
  assert.match(record, /dead-unbound-/);
  assert.equal(JSON.parse(readFileSync(record, 'utf8')).modelBinding, '0'.repeat(64));
  assert.match(f.errors.join('\n'), /quarantined.*unbound/);
  assert.doesNotMatch(JSON.stringify([f.errors, before, after, bad]), /PRIVATE|0{64}/);
  await restored.dispose();
  f.space.autoMemoryEnabled = false;
  const disabled = f.start();
  assert.equal(disabled.status().quarantinedTurns, 1);
  assert.equal(disabled.status().pendingCount, 0);
});

test('a retained all-zero v2 batch never falls back to an external model at startup', async t => {
  const f = fixture(t, { paused: true });
  const session = { id: 'same' };
  const first = f.start();
  await turn(first, session, 'denied');
  const [path] = f.files();
  await turn(first, session, 'valid', { n: 2 });
  await first.dispose();
  const batch = JSON.parse(readFileSync(path, 'utf8'));
  writeFileSync(path, JSON.stringify({ ...batch, version: 2, modelBinding: '0'.repeat(64) }));
  f.space.paused = false;
  const restored = f.start();
  await restored.flush();
  assert.deepEqual(f.requests.map(r => r.payload.messages[0].content[0].text), ['valid']);
  assert.equal(restored.status().quarantinedTurns, 1);
  assert.equal(restored.status().pendingCount, 0);
  restored.setPaused(true);
  await turn(restored, session, 'queued', { n: 3 });
  await restored.dispose();
  const dead = f.files().find(file => file.includes('dead-unbound-'));
  writeFileSync(dead, 'PRIVATE');
  const reopened = f.start();
  await reopened.flush();
  assert.equal(reopened.status().unreadableDeadLetters, 1);
  assert.deepEqual(f.requests.map(r => r.payload.messages[0].content[0].text), ['valid', 'queued']);
  assert.equal(readFileSync(dead, 'utf8'), 'PRIVATE');
  assert.match(f.errors.join('\n'), /unreadable dead letter/);
  assert.doesNotMatch(f.errors.join('\n'), /PRIVATE/);
});

test('only repeated payload rejections release the FIFO, even across restarts', async t => {
  for (const status of [400, 413, 415, 422]) {
    const f = fixture(t);
    f.onSend(async payload => payload.messages[0].content[0].text === 'bad'
      ? { ok: false, status: f.requests.length === 1 ? 400 : status, error: 'PRIVATE' } : { ok: true });
    const session = { id: 'same' };
    const first = f.start();
    await turn(first, session, 'bad');
    await turn(first, session, 'good', { n: 2 });
    assert.equal(first.status().pendingCount, 2);
    await first.dispose();
    const second = f.start();
    await second.flush();
    assert.equal(second.status().pendingCount, 0);
    assert.equal(second.status().quarantinedBatches, 1);
    await second.dispose();
    await f.start().flush();
    assert.deepEqual(f.requests.map(r => r.payload.messages[0].content[0].text), ['bad', 'bad', 'good']);
    assert.deepEqual(f.requests[0].payload, f.requests[1].payload);
    assert.match(f.files()[0], new RegExp('dead-http-' + status + '-'));
    assert.doesNotMatch(JSON.stringify(f.errors), /PRIVATE/);
  }
});

test('repeated backend, auth or temporary route failures keep the original FIFO intact', async t => {
  const f = fixture(t);
  const session = { id: 'same' };
  const writer = f.start();
  f.onSend(async () => { throw new Error('timeout'); });
  await turn(writer, session, 'first');
  await turn(writer, session, 'later', { n: 2 });
  for (const status of [401, 408, 409, 429, 503]) {
    f.onSend(async () => ({ ok: false, status, modelUnconfigured: status === 409, rejection: 'PRIVATE' }));
    for (let count = 0; count < 2; count++) {
      writer.setPaused(true);
      assert.equal((await writer.setPaused(false)).ok, false);
      assert.equal(writer.status().pendingCount, 2);
    }
  }
  f.onSend(async () => ({ ok: true }));
  writer.setPaused(true);
  await writer.setPaused(false);
  for (const item of f.requests.slice(0, -1)) assert.deepEqual(item.payload, f.requests[0].payload);
  assert.equal(f.requests.at(-1).payload.messages[0].content[0].text, 'later');
  assert.equal(writer.status().delivered, 2);
  assert.equal(writer.status().quarantinedBatches, 0);
  assert.doesNotMatch(f.errors.join('\n'), /PRIVATE/);
});

test('a synthetic model error or a rejected continuation cannot condemn the original payload', async t => {
  let mode = 'exception';
  const hostModel = {
    begin: () => 'bound',
    finish: () => 'a'.repeat(64),
    async deliver(binding, payload, signal, send) {
      if (mode === 'exception') return { ok: false, status: 422, rejection: 'unbound' };
      const response = await send(payload);
      if (mode === 'resume') return send({ request_id: payload.request_id, stenoResume: 'resume' });
      return response;
    },
  };
  const f = fixture(t, { backend: { hostModel, llmConfigured: true } });
  f.onSend(async payload => payload.stenoResume ? { ok: false, status: 422 } : { ok: true });
  const writer = f.start();
  await turn(writer, { id: 'same' }, 'first');
  for (mode of ['exception', 'resume', 'resume', 'normal']) {
    writer.setPaused(true);
    await writer.setPaused(false);
  }
  assert.equal(writer.status().delivered, 1);
  assert.equal(writer.status().quarantinedBatches, 0);
  assert.equal(new Set(f.requests.map(item => item.payload.request_id)).size, 1);
});

test('single writer lock, in-flight cancellation, safe replay and idempotent dispose', async t => {
  const f = fixture(t);
  const started = deferred();
  f.onSend(async (_, signal) => {
    started.resolve();
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
    return { ok: true };
  });
  const first = f.start();
  assert.throws(() => f.start(), /project.*busy/);
  const pending = turn(first, { id: 'one' }, 'first');
  const another = turn(first, { id: 'two' }, 'second');
  await started.promise;
  assert.equal(f.requests.length, 1);
  await Promise.all([first.dispose(), first.dispose(), pending, another]);
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].signal.aborted, true);
  assert.equal(f.files().length, 2);
  assert.equal(existsSync(join(f.directory, '.lock')), false);
  f.onSend(async () => ({ ok: true }));
  await f.start().flush();
  assert.equal(f.requests.length, 3);
  assert.deepEqual(f.requests[0].payload, f.requests[1].payload);
});

test('never replay after space, credential or endpoint rebinding; preserve corrupt records', async t => {
  const f = fixture(t, { autoMemoryInterval: 3, tokenDigest: 'PRIVATE-DIGEST' });
  const first = f.start();
  await turn(first, { id: 'one' }, 'PRIVATE');
  await first.dispose();
  const [record] = f.files();
  const before = readFileSync(record);
  assert.doesNotMatch(before.toString(), /PRIVATE-DIGEST/);
  for (const key of ['id', 'endpoint', 'tokenFile', 'tokenDigest']) {
    const original = f.space[key];
    f.space[key] = original + 'x';
    assert.throws(() => f.start(), /foreign/);
    f.space[key] = original;
    assert.deepEqual(readFileSync(record), before);
  }
  writeFileSync(record, 'PRIVATE');
  assert.throws(() => f.start(), /invalid/);
  assert.equal(readFileSync(record, 'utf8'), 'PRIVATE');
  assert.equal(f.requests.length, 0);
  assert.doesNotMatch(JSON.stringify(f.errors), /PRIVATE/);
});

test('recover a partial after an unclean host exit without rewriting legacy records', async t => {
  const f = fixture(t, { autoMemoryInterval: 3 });
  mkdirSync(f.directory);
  const legacy = join(f.directory, 'ready-legacy.json');
  writeFileSync(legacy, 'legacy record');
  const url = new URL('../plugins/dsh-steno-plugin/package/lib/auto-memory.mjs', import.meta.url);
  const code = `
    import { createAutoMemory } from ${JSON.stringify(url.href)};
    const writer = createAutoMemory({ ...${JSON.stringify(f.space)}, check: async () => {} });
    const moment = Date.now();
    ${turn.toString()}
    const result = await turn(writer, { id: 'before-exit' }, 'recover');
    if (!result.ok) throw new Error(result.error);
    // Exit without calling dispose; the next host must recover both lock and batch.
  `;
  const child = spawnSync(process.execPath, ['--input-type=module', '-e', code], {
    encoding: 'utf8', windowsHide: true, timeout: 10000,
  });
  assert.equal(child.status, 0, child.stderr);
  assert.equal(existsSync(join(f.directory, '.lock')), true);
  const recovered = f.start();
  await recovered.flush();
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].payload.messages[0].content[0].text, 'recover');
  assert.equal(readFileSync(legacy, 'utf8'), 'legacy record');
  await recovered.dispose();
  assert.equal(existsSync(join(f.directory, '.lock')), false);
});

test('refuse queue directory junctions without touching their targets', t => {
  const f = fixture(t);
  const other = join(f.space.dataDir, 'other');
  mkdirSync(other);
  symlinkSync(other, f.directory, process.platform === 'win32' ? 'junction' : 'dir');
  assert.throws(() => f.start(), /project.*queue/);
  assert.deepEqual(readdirSync(other), []);
});

test('worker capability is live, and an unrelated 503 is not an unconfigured model', async t => {
  const managed = fixture(t, { managed: true, paused: true });
  const writer = managed.start();
  assert.equal(writer.status().autoMemoryState, 'paused_by_switch');
  managed.space.backend = { llmConfigured: true };
  await writer.setPaused(false);
  assert.equal(writer.status().autoMemoryState, 'running');
  managed.space.backend = { llmConfigured: false };
  assert.equal(writer.status().autoMemoryState, 'model_unconfigured');
  managed.onSend(async () => ({ ok: false, status: 503, error: 'PRIVATE' }));
  assert.equal((await turn(writer, { id: 's' }, 'PRIVATE')).ok, false);
  assert.equal(writer.status().autoMemoryState, 'model_unconfigured');
  assert.equal(writer.status().pendingCount, 1);
  assert.equal(writer.status().lastError, 'request rejected (HTTP 503)');
  assert.doesNotMatch(JSON.stringify(writer.status()), /PRIVATE/);

  const remote = fixture(t, { managed: false });
  remote.onSend(async () => ({ ok: false, status: 503, error: 'service overloaded' }));
  const external = remote.start();
  assert.equal(external.status().autoMemoryState, 'running');
  await turn(external, { id: 's' }, 'queued');
  assert.equal(external.status().autoMemoryState, 'delivery_failed');
  remote.onSend(async () => ({
    ok: false, status: 503, error: 'HTTP 503: Steno auto memory requires LLM_BASE_URL or LLM_API_KEY',
  }));
  external.setPaused(true);
  await external.setPaused(false);
  assert.equal(external.status().autoMemoryState, 'model_unconfigured');
  assert.doesNotMatch(external.status().lastError, /LLM_API_KEY|project/);
  remote.onSend(async () => ({ ok: true }));
  external.setPaused(true);
  await external.setPaused(false);
  assert.equal(external.status().autoMemoryState, 'running');
  assert.equal(external.status().pendingCount, 0);
  assert.equal(external.status().lastError, null);
});

test('old-session turn survives a workspace switch; paused restarts keep partial batches byte-for-byte', async t => {
  let probes = 0;
  const f = fixture(t, { autoMemoryInterval: 5, check: async () => { probes++; } });
  const writer = f.start();
  const session = { id: 'before-switch' };
  const event = (type, data) => writer.capture(session, { type, data, time: moment });
  event('turn/start', { turn: 1 });
  event('user/message', { source: { kind: 'user' }, content: 'before' });
  writer.setPaused(true);
  event('assistant/message', { message: { content: 'after' } });
  await event('turn/end', { turn: 1, reason: { kind: 'completed' } });
  await turn(writer, session, 'second', { n: 2 });
  assert.equal(writer.status().pendingCount, 2);
  assert.equal(writer.status().pendingBatches, 1);
  assert.equal(writer.status().autoMemoryEnabled, true);
  assert.equal(writer.status().autoMemoryState, 'paused_by_switch');
  assert.equal((await writer.flush()).paused, true);
  assert.equal(probes, 0);
  const [record] = f.files();
  const before = readFileSync(record);
  assert.equal(JSON.parse(before).sealed, false);
  writer.setEnabled(false);
  assert.equal(writer.status().autoMemoryState, 'disabled');
  await turn(writer, session, 'NEVER');
  await writer.dispose();

  Object.assign(f.space, { paused: true, autoMemoryEnabled: false });
  const disabled = f.start();
  assert.equal(disabled.status().pendingCount, 2);
  assert.equal(disabled.status().autoMemoryEnabled, false);
  assert.equal(existsSync(join(f.directory, '.lock')), false);
  disabled.setEnabled(true);
  assert.equal(disabled.status().autoMemoryState, 'paused_by_switch');
  await disabled.dispose();
  f.space.autoMemoryEnabled = true;
  const resumed = f.start();
  await resumed.flush();
  assert.equal(resumed.status().pendingCount, 2);
  assert.deepEqual(readFileSync(record), before);
  assert.equal(f.requests.length, 0);
  await resumed.setPaused(false);
  assert.equal(f.requests.length, 1);
  const [{ payload }] = f.requests;
  assert.equal(payload.request_id, JSON.parse(before).id);
  assert.deepEqual(payload.messages.map(m => m.content[0].text), ['before', 'after', 'second', 'reply']);
  assert.equal(resumed.status().pendingCount, 0);
  assert.equal(resumed.status().autoMemoryState, 'running');
});

for (const accepted of [true, false]) {
  test(`pausing does not redirect, cancel or duplicate in-flight requests (accepted=${accepted})`, async t => {
    const f = fixture(t);
    const barrier = deferred();
    const started = deferred();
    f.onSend(async () => {
      started.resolve();
      return barrier.promise;
    });
    const writer = f.start();
    const first = turn(writer, { id: 'old' }, 'first');
    await started.promise;
    const queued = turn(writer, { id: 'old' }, 'second');
    assert.equal(writer.setPaused(true).paused, true);
    assert.equal(f.requests[0].signal.aborted, false);
    assert.equal(writer.status().pendingCount, 2);
    barrier.resolve({ ok: accepted, status: accepted ? 200 : 401 });
    await Promise.all([first, queued]);
    assert.equal(f.requests.length, 1);
    assert.equal(writer.status().autoMemoryState, 'paused_by_switch');
    assert.equal(writer.status().pendingCount, accepted ? 1 : 2);
    f.onSend(async () => ({ ok: true }));
    await writer.setPaused(false);
    assert.equal(writer.status().pendingCount, 0);
    assert.equal(writer.status().delivered, 2);
    assert.deepEqual(f.requests.map(r => r.payload.messages[0].content[0].text),
      accepted ? ['first', 'second'] : ['first', 'first', 'second']);
    if (!accepted) assert.deepEqual(f.requests[0].payload, f.requests[1].payload);
  });
}

test('idempotent switches do not bypass batching; auto off discards incomplete turns only', async t => {
  const f = fixture(t, { autoMemoryInterval: 3 });
  const writer = f.start();
  const session = { id: 's' };
  await turn(writer, session, 'keep');
  await writer.setPaused(false);
  await writer.setEnabled(true);
  assert.equal(writer.status().pendingCount, 1);
  assert.equal(f.requests.length, 0);
  writer.capture(session, { type: 'turn/start', data: { turn: 2 } });
  writer.capture(session, { type: 'user/message', data: { source: { kind: 'user' }, content: 'discard' } });
  writer.setEnabled(false);
  await writer.setEnabled(true);
  writer.capture(session, { type: 'assistant/message', data: { message: { content: 'discard' } } });
  await writer.capture(session, { type: 'turn/end', data: { turn: 2, reason: { kind: 'completed' } } });
  await writer.flush();
  assert.equal(f.requests.length, 1);
  assert.deepEqual(f.requests[0].payload.messages.map(m => m.content[0].text), ['keep', 'reply']);
});

test('model changes seal separate batches; restart never falls back to the ambient account', async t => {
  const routes = ['a'.repeat(64), 'b'.repeat(64)];
  let selected = routes[0];
  const hostModel = {
    begin: () => selected,
    finish: saved => saved === selected ? saved : '0'.repeat(64),
    deliver: (binding, payload, signal, deliver) => {
      assert.equal(signal.aborted, false);
      if (binding !== selected) return { ok: false, status: 409, modelUnconfigured: true };
      return deliver(payload);
    },
  };
  const backend = { llmConfigured: true, hostModel };
  const f = fixture(t, { managed: true, backend, paused: true, autoMemoryInterval: 4 });
  const session = { id: 'PRIVATE-SESSION' };
  const first = f.start();
  await turn(first, session, 'one');
  selected = routes[1];
  await turn(first, session, 'two', { n: 2 });
  const stored = f.files().map(file => readFileSync(file, 'utf8'));
  assert.doesNotMatch(JSON.stringify(stored), /PRIVATE-SESSION|PRIVATE-ACCOUNT/);
  const batches = stored.map(text => JSON.parse(text)).sort((a, b) => a.order - b.order);
  assert.deepEqual(batches.map(b => [b.version, b.modelBinding, b.sealed]),
    [[2, routes[0], true], [2, routes[1], false]]);
  await first.dispose();

  f.space.paused = false;
  f.space.backend = { llmConfigured: true };
  const external = f.start({ LLM_API_KEY: 'PRIVATE-ACCOUNT' });
  assert.equal((await external.flush()).ok, false);
  assert.equal(f.requests.length, 0);
  assert.equal(external.status().pendingCount, 2);
  assert.equal(external.status().autoMemoryState, 'model_unconfigured');
  await external.dispose();
  f.space.backend = backend;
  const restored = f.start();
  assert.equal((await restored.flush()).ok, false);
  assert.equal(f.requests.length, 0);
  await turn(restored, { id: 'other' }, 'third');
  await restored.flush();
  assert.equal(f.requests.length, 1);
  assert.equal(restored.status().autoMemoryState, 'model_unconfigured');
  selected = routes[0];
  restored.setPaused(true);
  await restored.setPaused(false);
  assert.equal(restored.status().pendingCount, 1);
  selected = routes[1];
  restored.setPaused(true);
  await restored.setPaused(false);
  assert.equal(restored.status().autoMemoryState, 'running');
  assert.equal(restored.status().pendingCount, 0);
  assert.deepEqual(f.requests.map(req => req.payload.messages[0].content[0].text), ['third', 'one', 'two']);
  assert.equal(f.requests[1].payload.request_id, batches[0].id);
  assert.equal(f.requests[2].payload.request_id, batches[1].id);
  assert.doesNotMatch(JSON.stringify(f.requests.map(req => req.payload)), /modelBinding|PRIVATE/);
});

test('a switch while awaiting the host route prevents dispatch, but allows an exact authorized resume', async t => {
  const ready = deferred();
  const waiting = deferred();
  const hostModel = {
    begin: () => 'route',
    finish: () => 'f'.repeat(64),
    async deliver(binding, payload, signal, deliver) {
      assert.equal(binding, 'f'.repeat(64));
      waiting.resolve();
      await ready.promise;
      return deliver(payload);
    },
  };
  const f = fixture(t, { managed: true, backend: { llmConfigured: true, hostModel } });
  const writer = f.start();
  const result = turn(writer, { id: 'old' }, 'one');
  await waiting.promise;
  writer.setPaused(true);
  ready.resolve();
  assert.equal((await result).paused, true);
  assert.equal(f.requests.length, 0);
  assert.equal(writer.status().pendingCount, 1);
  await writer.setPaused(false);
  assert.equal(f.requests.length, 1);
  assert.equal(writer.status().pendingCount, 0);
});

test('invalid or downgraded model bindings block replay and never enter diagnostics', async t => {
  const f = fixture(t, { paused: true });
  const writer = f.start();
  await turn(writer, { id: 's' }, 'one');
  await writer.dispose();
  const [record] = f.files();
  const batch = JSON.parse(readFileSync(record, 'utf8'));
  assert.equal(batch.version, 1);
  for (const [version, modelBinding] of [[1, 'a'.repeat(64)], [2, undefined], [2, 'PRIVATE']]) {
    writeFileSync(record, JSON.stringify({ ...batch, version, modelBinding }));
    assert.throws(() => f.start(), /invalid/);
  }
  assert.equal(f.requests.length, 0);
  assert.doesNotMatch(JSON.stringify(f.errors), /PRIVATE/);
});

test('a paused bridge may complete only the already dispatched request, not start the next batch', async t => {
  const ready = deferred();
  const waiting = deferred();
  const hostModel = {
    begin: () => 'route',
    finish: () => 'f'.repeat(64),
    async deliver(binding, payload, signal, deliver) {
      const resume = { request_id: payload.request_id, stenoResume: 'temporary', completion: {} };
      assert.throws(() => deliver(resume), /Invalid model continuation/);
      await deliver(payload);
      waiting.resolve();
      await ready.promise;
      assert.throws(() => deliver(payload), /Invalid model continuation/);
      assert.throws(() => deliver({ ...resume, request_id: 'another' }), /Invalid model continuation/);
      return deliver(resume);
    },
  };
  const f = fixture(t, { managed: true, backend: { llmConfigured: true, hostModel } });
  const writer = f.start();
  const first = turn(writer, { id: 'old' }, 'one');
  await waiting.promise;
  writer.setPaused(true);
  await turn(writer, { id: 'old' }, 'two');
  ready.resolve();
  assert.equal((await first).ok, true);
  assert.equal(f.requests.length, 2);
  assert.equal(f.requests[0].payload.request_id, f.requests[1].payload.request_id);
  assert.equal(f.requests[1].payload.stenoResume, 'temporary');
  assert.equal(writer.status().pendingCount, 1);
  assert.equal(writer.status().delivered, 1);
});

test('duplicate events never recapture a turn; pending and delivered IDs survive a restart', async t => {
  const f = fixture(t, { paused: true });
  const session = { id: 'private-identity' };
  const first = f.start();
  await turn(first, session, 'private-sentence');
  assert.equal((await turn(first, session, 'private-sentence')).duplicate, true);
  assert.equal(first.status().pendingCount, 1);
  await first.dispose();

  const second = f.start();
  assert.equal((await turn(second, session, 'private-sentence')).duplicate, true);
  assert.equal(second.status().pendingCount, 1);
  const [batch] = f.files();
  const bytes = readFileSync(batch);
  await second.setPaused(false);
  assert.equal(f.requests.length, 1);
  await second.dispose();

  // Simulate a crash between durable acknowledgement and unlink.
  writeFileSync(batch, bytes);
  const hash = readFileSync(join(f.directory, 'accepted.turns'), 'utf8');
  assert.match(hash, /^[a-f0-9]{64}\n$/);
  f.space.paused = false;
  const restored = f.start();
  assert.equal((await turn(restored, session, 'private-sentence')).duplicate, true);
  assert.equal(restored.status().pendingCount, 0);
  await turn(restored, session, 'private-sentence', { n: 2 });
  assert.equal(f.requests.length, 2);
  assert.notEqual(f.requests[0].payload.request_id, f.requests[1].payload.request_id);
});

test('receiving the same message notification twice retains only the original host event', async t => {
  const f = fixture(t);
  const writer = f.start();
  const session = { id: 'replayed' };
  const emit = (type, data, seq) => writer.capture(session, { type, data, seq, time: moment });
  emit('turn/start', { turn: 1 }, 0);
  for (let i = 0; i < 2; i++) {
    emit('user/message', { source: { kind: 'user' }, content: 'same event' }, 1);
  }
  emit('assistant/message', { message: { content: 'response' } }, 2);
  await emit('turn/end', { turn: 1, reason: { kind: 'completed' } }, 3);
  await emit('turn/end', { turn: 1, reason: { kind: 'completed' } }, 3);
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].payload.messages.length, 2);
});
