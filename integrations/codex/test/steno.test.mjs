import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import { once } from 'node:events';
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync,
} from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { buildMarketplace } from '../build.mjs';
import { codexExtensions } from '../plugins/steno/lib/bridge.mjs';
import { createStdioEndpoint } from '../plugins/steno/runtime.mjs';

const id = '00000000-0000-0000-0000-000000000001';
const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex');
const json = (path, value) => writeFileSync(path, JSON.stringify(value) + '\n');
function temp(t) {
  const root = mkdtempSync(join(tmpdir(), 'steno-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}

async function fixture(t) {
  const root = temp(t);
  const cwd = join(root, '中文 workspace');
  const home = join(root, 'profile');
  const profile = process.env.CODEX_HOME;
  process.env.CODEX_HOME = home;
  t.after(() => {
    if (profile === undefined) delete process.env.CODEX_HOME;
    else process.env.CODEX_HOME = profile;
  });
  const rollout = join(home, 'sessions/2026/12/17/rollout-test-' + id + '.jsonl');
  const file = join(home, 'steno/registry.json');
  const dataDir = join(root, 'data');
  const tokenFile = join(dataDir, 'control', 'instance-token');
  const pool = join(root, 'content');
  const hotDir = join(pool, 'pools');
  const originalDir = join(pool, 'original');
  for (const dir of [cwd, dirname(rollout), dirname(file), dirname(tokenFile), join(dataDir, 'memory'), hotDir, originalDir]) {
    mkdirSync(dir, { recursive: true });
  }
  const token = randomBytes(32).toString('hex');
  writeFileSync(tokenFile, token);
  const messages = ['事实一', '确认', '事实二', '收到', '密码：dummy', '不写', '跨天', '次日'];
  const record = () => writeFileSync(rollout, [
    { type: 'session_meta', payload: { id, cwd, thread_source: 'user' } },
    ...messages.map((text, i) => ({
      type: 'response_item', timestamp: i === 7 ? '2026-12-18T17:00:00Z' : '2026-12-17T17:00:00Z',
      payload: { type: 'message', phase: 'final_answer', role: i % 2 ? 'assistant' : 'user',
        content: [{ type: i % 2 ? 'output_text' : 'input_text', text }] },
    })),
  ].map(row => JSON.stringify(row)).join('\n') + '\n');
  record();
  const requests = [];
  const server = createServer(async (req, res) => {
    assert.equal(req.headers['x-reme-api-token'], token);
    let body = '';
    for await (const data of req) body += data;
    requests.push({ job: req.url, body: JSON.parse(body) });
    res.end(JSON.stringify({ success: true, metadata: { health: { healthy: true }, n_messages: 2 } }));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  const endpoint = 'http://127.0.0.1:' + server.address().port;
  const users = [{ id: 'U1', who: 'User' }, { id: 'A1', who: 'Assistant' }];
  const rules = [{ id: 'R01', scene: 'test', constraint: 'protected' }];
  const hashes = dir => ['persona', 'rules'].map(key => sha(join(dir, key + '.json')));
  json(join(originalDir, 'persona.json'), users.slice(0, 1));
  json(join(originalDir, 'rules.json'), rules);
  json(join(hotDir, 'persona.json'), users);
  json(join(hotDir, 'rules.json'), rules);
  json(join(pool, 'release.json'), { hashes: hashes(hotDir) });
  json(join(pool, 'public.json'), { profile: users[0], additional: users[1], rules: {}, public: [] });
  const mapFile = join(root, 'map.json');
  json(mapFile, { nodes: [] });
  const budgetModule = join(root, 'budget.mjs');
  writeFileSync(budgetModule, [
    "import {readFileSync,existsSync} from 'node:fs'; import {join,basename} from 'node:path';",
    "export function packPools(dir){",
    " if (basename(dir)==='pools' && existsSync(join(dir,'../reject-live'))) throw Error('fail after rename');",
    " const included=['rules','persona'].flatMap(k=>JSON.parse(readFileSync(join(dir,k+'.json'))));",
    " return {tokens:10,included,skipped:[],text:JSON.stringify(included)}; }",
  ].join('\n'));
  const policy = { allowExternalSave: true, hotPublisher: {
    originalDir, baseline: hashes(originalDir), mapFile, budgetModule, budgetSHA256: sha(budgetModule),
  } };
  const registry = {
    spaces: [{ id: 'alpha', managed: false, workspaceDirs: [cwd], dataDir, hotDir, tokenFile, endpoint }],
    codex: { spaces: { alpha: policy } },
  };
  json(file, registry);
  function connect() {
    const { call } = createStdioEndpoint({ file, cwd, legacy: false, extensions: codexExtensions });
    return async (name, args = {}) => {
      const result = await call(name, args);
      if (result.isError) throw new Error(result.text);
      return JSON.parse(result.text);
    };
  }
  return { cwd, home, file, connect, registry, requests, pool, messages, record, policy };
}

test('local preview rechecks credentials, date, range, authorization, stale data and overlapping submissions', async t => {
  const { connect, requests, file, registry, policy, messages, record } = await fixture(t);
  const call = connect();
  assert.equal((await call('codex_sessions'))[0].id, id);
  assert.equal((await call('codex_transcript', { id, query: '事实二' }))[0].line, 3);
  const range = { id, start: 1, end: 2 };
  const preview = await call('steno_preview', range);
  assert.equal(preview.date, '2026-12-18');
  assert.equal(preview.scope, 'alpha');
  const args = { ...range, digest: preview.digest, authorize_external: true };
  await assert.rejects(call('steno_preview', { id, start: 5, end: 6 }), /credential/);
  await assert.rejects(call('steno_preview', { id, start: 7, end: 8 }), /calendar/);
  await assert.rejects(call('steno_preview', { ...range, end: 3 }), /completed/);
  await assert.rejects(call('steno_save', { ...args, authorize_external: false }));
  await assert.rejects(call('steno_save', { ...args, digest: 'f'.repeat(64) }), /mismatch/);
  await assert.rejects(call('steno_save', { ...args, readSpace: 'beta' }));
  await assert.rejects(connect()('steno_save', args), /mismatch/);
  messages[0] += ' changed';
  record();
  await assert.rejects(call('steno_save', args), /mismatch/);
  messages[0] = '事实一';
  record();
  assert.equal(requests.length, 0);
  assert.equal((await call('steno_save', args)).acknowledged, true);
  const retry = connect();
  await retry('steno_preview', range);
  await assert.rejects(retry('steno_save', args), /submitted/);
  const overlapping = await retry('steno_preview', { ...range, end: 4 });
  await assert.rejects(retry('steno_save', { ...args, end: 4, digest: overlapping.digest }), /submitted/);
  policy.allowExternalSave = false;
  json(file, registry);
  const denied = connect();
  await denied('steno_preview', range);
  await assert.rejects(denied('steno_save', args), /authorized/);
  const sends = requests.filter(row => row.job === '/auto_memory');
  assert.equal(sends.length, 1);
  assert.deepEqual(sends[0].body.messages.map(row => row.content[0].text), ['事实一', '确认']);
  assert.equal(sends[0].body.request_id, preview.digest);
});

test('publish and read back; original rules, conflicts, changed bindings and failed publication are protected', async t => {
  const { connect, file, registry, policy, pool } = await fixture(t);
  const call = connect();
  const args = { scene: '测试', constraint: '合成规则' };
  for (const invalid of [{ id: 'R01' }, { id: 'R01', previous: 'protected' }, { constraint: 'password: dummy' }]) {
    await assert.rejects(call('steno_set_rule', { ...args, ...invalid }));
  }
  const { id } = await call('steno_set_rule', args);
  assert.equal((await call('steno_set_rule', args)).action, 'unchanged');
  const updated = { ...args, id, previous: args.constraint, constraint: '更新' };
  assert.equal((await call('steno_set_rule', updated)).action, 'updated');
  assert.equal((await call('steno_hot', { query: id })).rules[0].constraint, '更新');
  await assert.rejects(call('steno_set_rule', updated), /changed/);
  const snapshot = () => ['public.json', 'pools/persona.json', 'pools/rules.json', 'release.json'].map(key => sha(join(pool, key)));
  const before = snapshot();
  writeFileSync(join(pool, 'reject-live'), 'yes');
  await assert.rejects(call('steno_set_rule', args), /--publish/);
  assert.deepEqual(snapshot(), before);
  writeFileSync(policy.hotPublisher.mapFile, '{}');
  await assert.rejects(call('steno_set_rule', args), /--check/);
  assert.deepEqual(snapshot(), before);
  delete policy.hotPublisher;
  json(file, registry);
  await assert.rejects(call('steno_set_rule', args), /binding/);
  await assert.rejects(connect()('steno_set_rule', args), /disabled/);
  assert.deepEqual(snapshot(), before);
});

test('actual hook command injects only on a verified main thread; no Stop collector', async t => {
  const { cwd, home, file, requests, pool } = await fixture(t);
  json(join(pool, 'pools/persona.json'), [
    { id: 'U1', who: 'User', role: '作者', focus: '写作', taboo: '代发邮件' },
    { id: 'A1', who: 'Assistant', taboo: '擅自发布' },
    { id: 'A2', who: 'Reviewer', taboo: '' },
    { id: 'A3', who: 'Editor' },
  ]);
  const dir = join(import.meta.dirname, '../plugins/steno/hooks');
  const hooks = JSON.parse(readFileSync(join(dir, 'hooks.json'))).hooks;
  assert.deepEqual(Object.keys(hooks), ['SessionStart', 'UserPromptSubmit']);
  async function fire(turn, extra, hookDir = dir) {
    const child = spawn(process.execPath, [join(hookDir, 'inject.cjs')], {
      cwd, windowsHide: true, env: { ...process.env, CODEX_HOME: home, CODEX_THREAD_ID: id,
        STENO_REGISTRY: file, STENO_ENABLE_LEGACY_REME_ALIAS: '0' },
    });
    let text = '';
    child.stdout.setEncoding('utf8').on('data', block => { text += block; });
    child.stdin.end(JSON.stringify({ session_id: id, hook_event_name: 'UserPromptSubmit', turn_id: turn, cwd, ...extra }));
    const [status] = await once(child, 'close');
    assert.equal(status, 0);
    return JSON.parse(text).hookSpecificOutput?.additionalContext;
  }
  assert.equal(await fire('one', { agent_id: 'child' }), undefined);
  assert.equal(await fire('one', { cwd: home }), undefined);
  const startup = await fire('one', { hook_event_name: 'SessionStart', source: 'startup' });
  assert.match(startup, /R01/);
  assert.deepEqual(startup.split('人物画像\n')[1].split('\n软规矩')[0].split('\n'), [
    'U1 User 作者 写作 避免：代发邮件',
    'A1 Assistant 避免：擅自发布',
    'A2 Reviewer',
    'A3 Editor',
  ]);
  assert.equal(await fire('one'), undefined);
  assert.equal(await fire('one'), undefined);
  const built = buildMarketplace('codex', join(temp(t), 'marketplace'));
  const compact = await fire('two', { hook_event_name: 'SessionStart', source: 'compact' }, join(built, 'hooks'));
  assert.match(compact, /steno_write/);
  assert.equal(compact, startup);
  assert.deepEqual(requests.map(row => row.job), ['/health_check', '/health_check']);
});

test('both installed entry points have a self-contained, identical core and a single tool namespace', t => {
  const root = temp(t);
  for (const legacy of [false, true]) {
    const schemas = [];
    for (const host of ['codex', 'claude_code']) {
      const destination = join(root, host + '-' + legacy);
      const plugin = buildMarketplace(host, destination);
      assert.throws(() => buildMarketplace(host, destination));
      assert.ok(existsSync(join(plugin, 'core/index.mjs')));
      const input = ['initialize', 'tools/list', 'tools/call'].map((method, id) => JSON.stringify({
        jsonrpc: '2.0', id, method, params: { name: legacy ? 'reme_hot' : 'steno_hot' },
      })).join('\n') + '\n';
      const run = spawnSync(process.execPath, [join(plugin, 'server.mjs')], {
        cwd: root, windowsHide: true, input, encoding: 'utf8', timeout: 5000,
        env: { ...process.env, STENO_REGISTRY: join(root, 'absent.json'), STENO_ENABLE_LEGACY_REME_ALIAS: legacy ? '1' : '0' },
      });
      assert.equal(run.status, 0, run.stderr);
      const [init, list, denied] = run.stdout.trimEnd().split('\n').map(line => JSON.parse(line).result);
      assert.equal(init.serverInfo.name, 'Steno');
      assert.equal(list.tools.length, host === 'codex' ? 12 : 6);
      assert.ok(list.tools.every(tool => tool.name.startsWith(legacy ? 'reme_' : 'steno_') || tool.name.startsWith('codex_')));
      assert.equal(denied.isError, true);
      schemas.push(list.tools.slice(0, 6));
    }
    assert.deepEqual(schemas[0], schemas[1]);
  }
});
