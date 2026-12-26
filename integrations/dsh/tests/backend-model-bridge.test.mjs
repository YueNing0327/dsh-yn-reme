import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { setImmediate } from 'node:timers/promises';
import test from 'node:test';
import { Context } from '@deepseek-ai/cordis';
import { createHostModel } from '../plugins/dsh-steno-plugin/package/lib/host-model-bridge.mjs';

function fixture(t) {
  const ctx = new Context();
  const route = { provider: 'deepseek-account', model: 'example' };
  const session = {
    id: 'one', header: { cwd: 'work' },
    requestHeader: () => ({ config: route }), requestContext: () => route,
  };
  const sessions = new Map([[session.id, session]]);
  ctx.provide('sessions', { list: () => [...sessions.values()], get: id => sessions.get(id) });
  const account = { issuer: 'https://fixture.invalid', id: 'one' };
  ctx.provide('deepseekAccount', {
    async getState() {
      return { status: 'credential-stored', links: { usageUrl: account.issuer + '/usage' } };
    },
    async getDeviceIdentity() { return { userId: account.id }; },
    async getPlatformSession() { assert.fail('private credentials must stay within DSH'); },
  });
  const calls = [];
  const llm = {
    listProviders: () => [{ id: 'deepseek-account', name: 'DeepSeek Account' }],
    async prepareCall(config) {
      return {
        config,
        async *stream(options) {
          calls.push(options);
          yield { type: 'text-delta', index: 0, text: 'OK' };
          yield { type: 'finish', reason: { kind: 'stop' } };
        },
      };
    },
  };
  ctx.provide('llm', llm);
  const open = (id = 'default') => createHostModel(ctx, { id });
  const bridge = open();
  t.after(async () => { bridge.dispose(); await ctx.fiber.dispose(); });
  const payload = {
    request_id: 'request',
    session_id: 'dsh-' + createHash('sha256').update(session.id).digest('hex').slice(0, 24),
  };
  const sent = [];
  const send = async body => {
    sent.push(body);
    if (body.stenoResume) return { ok: Boolean(body.completion) };
    return {
      ok: true,
      metadata: {
        stenoPrompt: {
          request_id: body.request_id, resume: 'single-use',
          body: { model: 'worker-alias', messages: [{ role: 'user', content: 'synthetic' }] },
        },
      },
    };
  };
  const deliver = (binding, worker = bridge) =>
    worker.deliver(binding, payload, new AbortController().signal, send);
  const capture = () => bridge.finish(bridge.begin(session), session);
  return { ctx, bridge, calls, capture, account, llm, session, sessions, route, sent, deliver, open };
}

test('no implicit provider, even when a host model list is available', async t => {
  assert.equal(createHostModel({}, {}), undefined);
  const { bridge, session, route, account, capture, sent, deliver } = fixture(t);
  await bridge.ready;
  assert.equal(bridge.configured, false);
  assert.equal((await deliver(undefined)).modelUnconfigured, true);
  route.provider = 'deepseek';
  assert.equal(capture(), '0'.repeat(64));
  route.provider = 'deepseek-account';
  session.snapshotEvents = () => [{ type: 'request/header', data: { header: { config: { model: 'other' } } } }];
  assert.equal(capture(), '0'.repeat(64));
  session.snapshotEvents = () => [{
    type: 'assistant/message', data: { message: { source: { provider: route.provider, model: 'other' } } },
  }];
  assert.equal(capture(), '0'.repeat(64));
  delete session.snapshotEvents;
  account.id = undefined;
  const turn = bridge.begin(session);
  await setImmediate();
  const binding = bridge.finish(turn, session);
  assert.equal((await deliver(binding)).modelUnconfigured, true);
  assert.equal(sent.length, 0);
});

test('paused records resume only with the same live session, issuer, account, model and space', async t => {
  const { bridge, account, session, route, capture, deliver, open, sessions, sent, calls } = fixture(t);
  await bridge.ready;
  const binding = capture();
  assert.match(binding, /^[a-f\d]{64}$/);
  assert.equal(bridge.configured, true);
  const other = open('other');
  t.after(() => other.dispose());
  await other.ready;
  assert.equal((await deliver(binding, other)).modelUnconfigured, true);
  account.id = 'two';
  assert.equal((await deliver(binding)).modelUnconfigured, true);
  account.id = 'one';
  account.issuer = 'https://elsewhere.invalid';
  assert.equal((await deliver(binding)).modelUnconfigured, true);
  account.issuer = 'https://fixture.invalid';
  route.model = 'new-model';
  assert.equal((await deliver(binding)).modelUnconfigured, true);
  route.model = 'example';
  sessions.clear();
  assert.equal((await deliver(binding)).modelUnconfigured, true);
  sessions.set(session.id, session);
  assert.equal(sent.length, 0);
  const resumed = open();
  t.after(() => resumed.dispose());
  await resumed.ready;
  assert((await deliver(binding, resumed)).ok);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].provider, 'deepseek-account');
  assert.equal(calls[0].model, 'example');
  assert(!Object.hasOwn(calls[0], 'sessionId'));
  assert.equal(sent.length, 2);
  assert.equal(sent[1].completion.choices[0].message.content, 'OK');
});

for (const [event, key] of [
  ['credentials/record-updated', 'any'], ['deepseek-account/signed-out'],
  ['llm/adapters-updated'], ['internal/service', 'deepseekAccount'],
]) {
  test(event + ' cancels the original exchange before dispatch and rejects mixed turns', async t => {
    const { bridge, ctx, llm, session, capture, deliver, calls, sent } = fixture(t);
    await bridge.ready;
    const binding = capture();
    const begin = bridge.begin(session);
    const original = llm.prepareCall;
    llm.prepareCall = async (config, signal) => {
      ctx.emit(event, key);
      assert(signal.aborted);
      return original(config);
    };
    const response = await deliver(binding);
    assert.equal(response.modelUnconfigured, true);
    assert.equal(calls.length, 0);
    assert.equal(sent.length, 2);
    assert.equal(sent[1].completion, null);
    assert.equal(bridge.finish(begin, session), '0'.repeat(64));
  });
}
