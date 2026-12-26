// node tests/real-model-bridge.mjs NEW_OUTPUT_DIR PYTHON
// Real ReMe, AgentScope, loopback HTTP and durable writer. Only the embedding
// provider and the account/stream services are deterministic offline doubles.
import assert from 'node:assert/strict';
import { Context } from '@deepseek-ai/cordis';
import { randomUUID } from 'node:crypto';
import { mkdirSync, readFileSync, readdirSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { setImmediate } from 'node:timers/promises';
import { planSpaces } from '../plugins/dsh-steno-plugin/package/lib/space-plan.mjs';
import { startBackend } from '../plugins/dsh-steno-plugin/package/lib/backend.mjs';
import { StenoClient } from '../plugins/dsh-steno-plugin/package/lib/client.mjs';
import { createAutoMemory } from '../plugins/dsh-steno-plugin/package/lib/auto-memory.mjs';
import { localModels, isolatedEnvironment } from './real-spaces-models.mjs';
import { assertStopped, workerIdentity } from './real-spaces-host.mjs';

const [, , output, python] = process.argv;
assert(output && python);
const root = resolve(output);
mkdirSync(root, { mode: 0o700 });
const ctx = new Context();
const marker = 'STENOAUTOBRIDGE';
const route = { provider: 'deepseek-account', model: 'fixture-model' };
const session = {
  id: randomUUID(), header: { cwd: root },
  requestHeader: () => ({ config: route }), requestContext: () => route,
};
const account = {
  getState: async () => ({ status: 'credential-stored', links: { usageUrl: 'https://issuer.invalid/usage' } }),
  getDeviceIdentity: async () => ({ userId: 'synthetic-user' }),
};
const stats = { calls: 0, writes: 0, continuations: 0, errors: [] };
const llm = {
  listProviders: () => [{ id: route.provider, name: 'DeepSeek Account' }],
  prepareCall: async config => ({
    config,
    async *stream(options) {
      assert.deepEqual(config, route);
      assert(!options.sessionId);
      assert.equal(options.purpose, 'steno-auto-memory');
      const text = JSON.stringify(options.messages);
      const tools = options.tools.map(item => item.name);
      stats.calls++;
      if (tools.includes('daily_write') && !stats.writes) {
        const sessionId = text.match(/session_id=([a-zA-Z0-9_-]+)/)?.[1];
        const date = text.match(/\bdate=(\d{4}-\d{2}-\d{2})/)?.[1];
        assert(text.includes(marker) && sessionId && date);
        const args = {
          name: marker, description: 'Test ' + marker, content: 'Saved ' + marker, date,
          session_id: sessionId, metadata: { memory_tags: ['isolation'] },
        };
        stats.writes++;
        yield { type: 'tool-call-delta', index: 0, name: 'daily_write', id: 'c', argumentsDelta: JSON.stringify(args) };
        yield { type: 'finish', reason: { kind: 'tool-calls' } };
      } else {
        yield { type: 'text-delta', index: 0, text: 'Done.' };
        yield { type: 'finish', reason: { kind: 'stop' } };
      }
    },
  }),
};
ctx.provide('llm', llm);
ctx.provide('deepseekAccount', account);
ctx.provide('sessions', { list: () => [session], get: id => id === session.id ? session : undefined });
const models = await localModels();
const env = isolatedEnvironment(root, resolve(python), models.base);
for (const key of Object.keys(env)) if (/^(LLM_|OPENAI_)/.test(key)) delete env[key];
const deps = { ctx, env, rootDir: env.STENO_WORKSPACE_DIR, homeDir: env.HOME };
let space;
try {
  [space] = await planSpaces({ autoMemoryInterval: 1, autoDreamEnabled: true }, env, deps);
  assert(Number(new URL(space.endpoint).port) > 3465);
  space.backend = await startBackend(space, deps);
  assert(space.backend.hostModel);
  assert.equal(space.backend.dreamEnabled, false);
  assert.equal(workerIdentity(space.dataDir).dream, false);
  space.client = new StenoClient(space, { async fetchImpl(url, init) {
    assert.equal(new URL(url).origin, space.endpoint);
    const res = await fetch(url, init);
    if (url.endsWith('/auto_memory')) {
      const body = await res.clone().json();
      if (!body.success) stats.errors.push(body.answer ?? body.detail);
      if (body.metadata?.stenoPrompt) stats.continuations++;
    }
    return res;
  } });
  space.writer = createAutoMemory(space, deps);
  const capture = (type, data) => space.writer.capture(session, { type, data });
  capture('turn/start', { turn: 1 });
  capture('user/message', { source: { kind: 'user' }, content: 'Remember ' + marker });
  capture('assistant/message', { message: { content: 'Confirmed' } });
  await setImmediate();
  const result = await capture('turn/end', { turn: 1, reason: { kind: 'completed' } });
  assert(result.ok, JSON.stringify({ result, stats }));
  const status = space.writer.status();
  assert.equal(status.pendingCount, 0);
  assert.equal(status.autoMemoryState, 'running');
  assert.equal(stats.writes, 1);
  assert(stats.continuations >= 2);
  assert.equal(stats.calls, stats.continuations);
  assert.equal(models.stats.completions, 0);
  const daily = join(space.dataDir, 'memory', 'daily');
  const file = readdirSync(daily, { recursive: true }).find(name => name.endsWith(marker + '.md'));
  assert(file && readFileSync(join(daily, file), 'utf8').includes('Saved ' + marker));
  console.log(JSON.stringify({ ok: true, stats, daily: file, status }));
  // Leave a synthetic exchange waiting at shutdown, after exercising the
  // explicit cancellation path and the single-use nonce gate.
  const request = body => space.client.request('auto_memory', body, space, 30000);
  const start = async () => {
    const result = await request({
      request_id: randomUUID(), session_id: randomUUID(), date: '2026-01-02',
      messages: [{ name: 'user', role: 'user', content: [{ type: 'text', text: 'Synthetic cancellation' }] }],
    });
    assert(result.ok, result.error);
    return result.metadata.stenoPrompt;
  };
  const prompt = await start();
  const cancel = { request_id: prompt.request_id, stenoResume: prompt.resume, completion: null };
  assert.equal((await request({ ...cancel, request_id: randomUUID() })).status, 409);
  assert.match((await request(cancel)).error, /cancelled/);
  assert.match((await request(cancel)).error, /Invalid model continuation/);
  assert((await start()).resume);
  console.log('PASS: rejected mismatched request, cancelled suspended task, rejected replay, pending prompt at shutdown');
} finally {
  try {
    await space?.writer?.dispose();
    if (space?.backend) {
      await space.backend.dispose();
      console.log(JSON.stringify(await assertStopped({ ...space, pid: space.backend.pid })));
      assert.doesNotMatch(readFileSync(join(space.dataDir, 'control', 'backend.log'), 'utf8'),
        /Task was destroyed|was never awaited|never retrieved|Application shutdown failed/);
    }
  } finally {
    await ctx.fiber.dispose();
    await models.close();
  }
}
