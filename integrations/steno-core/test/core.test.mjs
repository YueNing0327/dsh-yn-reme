import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { failureResult, getToolDefinitions, openRegistry, resolveConfig, sanitizeRelativePath } from '../index.mjs';

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'steno-core-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const file = join(root, 'registry.json');
  const calls = [];
  const spaces = ['one', 'two'].map((id, index) => {
    const dataDir = join(root, id);
    const hotDir = join(dataDir, 'hot');
    const tokenFile = join(dataDir, 'control', 'instance-token');
    const cwd = join(root, 'workspace-' + id);
    for (const dir of [cwd, hotDir, join(dataDir, 'control'), join(dataDir, 'memory')]) {
      mkdirSync(dir, { recursive: true });
    }
    writeFileSync(tokenFile, 'local-test-' + id);
    writeFileSync(join(hotDir, 'persona.json'), JSON.stringify([{ id: 'U1', who: id }, { id: 'U2', who: 'other' }]));
    writeFileSync(join(hotDir, 'rules.json'), JSON.stringify([{ id: 'R1', scene: 'Tea' },
      { id: 'P1', related: ['R1', 'U1'], constraint: id }]));
    return { id, dataDir, tokenFile, workspaceDirs: [cwd], hotDir, managed: false, endpoint: 'http://127.0.0.1:' + (46501 + index) };
  });
  const save = (document = { spaces }) => writeFileSync(file, JSON.stringify(document));
  save();
  const state = { down: false };
  async function fetchImpl(url, options) {
    const body = JSON.parse(options.body);
    calls.push({ url, body });
    if (state.down) throw new Error('offline');
    if (state.changed) save({ spaces: [] });
    return Response.json({ success: true, answer: 'evidence', metadata: { health: { healthy: true }, items: ['digest/a.md'] } });
  }
  const open = (cwd = spaces[0].workspaceDirs[0]) => openRegistry(file, cwd, { fetchImpl });
  return { spaces, save, calls, state, open, root, file };
}

test('default closed definitions, neutral bilingual guidance, optional replacement namespace', () => {
  for (const legacy of [false, true]) {
    const tools = getToolDefinitions({ legacy });
    assert.equal(tools.length, 6);
    for (const tool of tools) {
      assert.equal(tool.name.startsWith(legacy ? 'reme_' : 'steno_'), true);
      assert.equal(tool.inputSchema.additionalProperties, false);
      assert.equal(Object.hasOwn(tool.inputSchema.properties, 'readSpace'), false);
      assert.match(tool.description, /[\p{Script=Han}]/u);
      assert.match(tool.description, /[a-z]/i);
    }
    assert.match(tools[0].description, /原始核心问题.*中性.*不预设.*_list.*_find.*_load.*_write.*supersedes_ids/);
    assert.doesNotMatch(tools[0].description, legacy ? /steno_/ : /reme_/);
  }
  assert.equal(resolveConfig({}, {}).endpoint, '');
  assert.equal(getToolDefinitions({ sharedReads: true }).filter(t => t.inputSchema.properties.readSpace).length, 4);
});

test('real argument boundary: no coercion, credential hints, routing overrides or mixed modes', async t => {
  const { open, calls } = fixture(t);
  const { call } = open();
  for (const extra of [{ queries: [] }, { queries: ['x','y','z'] }, { queries: [true] }, { min_score: -1 },
    { limit: 0 }, { query: ' ' }, { limit: 51 }, { limit: '5' }, { readSpace: 'two' }, { cwd: 'two' }, { space: 'two' }]) {
    assert.equal((await call('steno_search', { query: 'who', ...extra })).isError, true);
  }
  for (const extra of [{ path: 'x.md' }, { metadata: { readSpace: 'two' } }, { metadata: { supersedes_ids: [12] } },
    { metadata: { five4_item: { id: 'test' } } }, { summary: 'password: fake-value' }]) {
    assert.equal((await call('steno_write', { title: 'test', summary: 'test', ...extra })).isError, true);
  }
  for (const path of ['../x.md', 'C:/x.md', 'CON.md', 'a:x.md', 'x/.. /y.md']) assert.throws(() => sanitizeRelativePath(path));
  assert.equal(calls.length, 0);
});

test('query zero once, no invented subquery, min_score, file reads separate', async t => {
  const { open, calls } = fixture(t);
  const { call } = open();
  assert.equal((await call('steno_search', { query: ' user ' })).text, 'evidence');
  assert.deepEqual(calls[0].body, { query: 'user', min_score: 0, limit: 18 });
  await call('steno_search', { query: 'user', queries: ['who', 'when'], min_score: 0.15 });
  assert.deepEqual(calls.at(-1).body, { query: 'user', queries: ['user', 'who', 'when'], min_score: 0.15, limit: 18 });
  assert.equal((await call('reme_search', { query: 'user' })).isError, true);
  await call('reme_search', { query: 'user', queries: ['user', 'who'] }, { legacy: true });
  assert.deepEqual(calls.at(-1).body.queries, ['user', 'who']);
  const literal = await call('steno_find', { keyword: 'EVID' });
  assert.match(literal.text, /digest\/a.md:L1/);
  assert.deepEqual(calls.slice(-2).map(r => new URL(r.url).pathname), ['/list', '/load']);
});

test('hot reads authenticate and filter published relationships; no network for rejected overrides', async t => {
  const { open, calls, state } = fixture(t);
  const { call } = open();
  const { value } = await call('steno_hot', { query: 'tea' });
  assert.deepEqual(value.persona, [{ id: 'U1', who: 'one' }]);
  assert.equal(value.public[0].constraint, 'one');
  assert.equal((await call('steno_hot', { readSpace: 'two' })).isError, true);
  assert.equal(calls.length, 1);
  state.down = true;
  assert.equal((await call('steno_hot')).isError, true);
});

test('explicit one-way shared reads fail closed on owner outage; no server launch', async t => {
  const { spaces, save, open, calls, state } = fixture(t);
  spaces[0].sharedReadSpaces = ['two'];
  save();
  const { call } = open();
  const request = () => call('steno_list', { readSpace: 'two' });
  assert.equal((await request()).isError, false);
  assert.deepEqual(calls.map(r => r.url), [spaces[0].endpoint + '/health_check', spaces[1].endpoint + '/list']);
  for (const tool of ['steno_write', 'steno_hot']) assert.equal((await call(tool, { readSpace: 'two' })).isError, true);
  assert.equal((await open(spaces[1].workspaceDirs[0]).call('steno_list', { readSpace: 'one' })).isError, true);
  state.down = true;
  assert.equal((await request()).isError, true);
  assert.equal(calls.length, 3);
  assert.equal(calls[2].url, spaces[0].endpoint + '/health_check');
  state.down = false;
  assert.equal((await request()).isError, false);
});

test('nested broken binding never chooses a parent; unbound, revoked and redirected cwd reject', async t => {
  const { spaces, save, open, calls, state, root, file } = fixture(t);
  const cwd = spaces[0].workspaceDirs[0];
  const child = join(cwd, 'child');
  mkdirSync(child);
  spaces[1].workspaceDirs = [child];
  spaces[1].endpoint = 'invalid';
  save();
  const before = readFileSync(file);
  assert.throws(() => open(child));
  assert.throws(() => open(root));
  const link = join(root, 'junction');
  symlinkSync(cwd, link, 'junction');
  assert.throws(() => open(link));
  const { call } = open();
  assert.deepEqual(readFileSync(file), before);
  assert.equal(calls.length, 0);
  state.changed = true;
  assert.equal((await call('steno_search', { query: 'x' })).isError, true);
  assert.equal((await call('steno_list')).isError, true);
  assert.equal(calls.length, 1);
  assert.throws(() => open());
});

test('a token replaced after connection invalidates tools without contacting a new service', async t => {
  const { spaces, open, calls } = fixture(t);
  const { call } = open();
  writeFileSync(spaces[0].tokenFile, 'replacement');
  assert.equal((await call('steno_search', { query: 'x' })).isError, true);
  assert.equal(calls.length, 0);
});

test('links in local file reads and implicit parent/child hot sharing are rejected', async t => {
  const { spaces, open, save, calls, root } = fixture(t);
  const link = join(spaces[0].dataDir, 'memory', 'borrowed');
  symlinkSync(join(spaces[1].dataDir, 'memory'), link, 'junction');
  const { call } = open();
  assert.equal((await call('steno_load', { path: 'borrowed/a.md' })).isError, true);
  assert.equal((await call('steno_list', { path: 'borrowed' })).isError, true);
  assert.equal(calls.length, 0);
  spaces[0].hotDir = join(root, 'published');
  spaces[1].hotDir = join(spaces[0].hotDir, 'pools');
  save();
  assert.throws(() => open(spaces[1].workspaceDirs[0]));
});

test('model errors retain the scope and cause, not paths or response secrets', () => {
  for (const path of [String.raw`P:\private\config.json`, '/private/config.json', String.raw`\\host\private\note`]) {
    const result = failureResult(new Error("[alpha] ENOENT: lstat '" + path + "'"));
    assert.match(result.text, /alpha.*ENOENT/);
    assert.doesNotMatch(JSON.stringify(result), /private/);
  }
  assert.doesNotMatch(failureResult(new Error('access_token: fake-secret')).text, /fake-secret/);
});
