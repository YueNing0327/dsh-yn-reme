import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import {
  existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { apply, SpaceRegistry } from '../index.mjs';
import { parseSpaces, planSpaces } from '../plugins/dsh-steno-plugin/package/lib/space-plan.mjs';

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'steno-isolation-'));
  const runtime = { homeDir: root, rootDir: join(root, 'private'), baseDir: join(root, 'profile') };
  const memory = new Map(), tools = new Map(), events = new Map(), sessions = new Map();
  const calls = [];
  const ctx = {
    sessions, tools: { register(tool) { tools.set(tool.name, tool); }, has: name => tools.has(name) },
    logger: { error() {}, info() {} },
    on: (key, callback) => events.set(key, callback),
    provide: (key, value) => memory.set(key, value),
  };
  const dirs = name => {
    const path = join(root, name);
    mkdirSync(path, { recursive: true });
    return path;
  };
  const rows = ['default', 'project-b'].map((id, index) => {
    const hotDir = dirs(id + '/hot');
    const tokenFile = join(dirs(id + '/control'), 'instance-token');
    writeFileSync(tokenFile, randomBytes(32).toString('hex'));
    writeFileSync(join(hotDir, 'rules.json'), JSON.stringify([{ id: 'R', scene: 's', constraint: id, anchor: 'a', priority: 1 }]));
    writeFileSync(join(hotDir, 'persona.json'), '[]');
    return {
      id, workspaceDirs: [dirs(index ? 'a' : 'ab')], managed: false, endpoint: 'http://127.0.0.1:' + (27121 + index),
      dataDir: join(root, id), hotDir, tokenFile, autoMemoryEnabled: false,
    };
  });
  const options = { spaces: rows, workspaceDir: runtime.rootDir, enableMemoryPanel: false };
  const session = (id, cwd, header = {}) => {
    const value = { id, header: { id, cwd, ...header } };
    sessions.set(id, value);
    return value;
  };
  const primary = session('one', dirs('ab/sub'));
  const secondary = session('two', dirs('a/sub'));
  async function mount(respond) {
    await apply(ctx, options, { ...runtime, env: {}, defineTool: d => d, async fetchImpl(url, req) {
      const row = rows.find(r => url.startsWith(r.endpoint + '/'));
      assert.equal(req.redirect, 'error');
      assert.equal(req.headers['X-ReMe-API-Token'], readFileSync(row.tokenFile, 'utf8'));
      calls.push({ space: row.id, job: new URL(url).pathname, body: JSON.parse(req.body) });
      return respond?.(row.id, req) ?? Response.json({ success: true, answer: row.id, metadata: { health: { healthy: true } } });
    } });
    return memory.get('stenoMemory').registry;
  }
  const execute = (session, args = {}, name = 'steno_search') =>
    tools.get(name).execute(name === 'steno_search' ? { query: 'owner', ...args } : args, { cwd: primary.header.cwd, agent: { session, cwd: primary.header.cwd } });
  t.after(async () => {
    await events.get('dispose')?.();
    rmSync(root, { recursive: true, force: true, maxRetries: 8, retryDelay: 50 });
  });
  return { rows, dirs, tools, root, options, runtime, calls, mount, execute, session, primary, secondary, events };
}

test('new spaces: independent paths, random tokens, state without secrets, stable restart', async t => {
  const { runtime } = fixture(t);
  const first = await planSpaces({}, {}, runtime);
  assert.equal(first.length, 1);
  assert.equal(first[0].id, 'default');
  const config = { spaces: [{ id: 'science', autoMemoryEnabled: false }] };
  const spaces = await planSpaces(config, {}, runtime);
  assert.equal(spaces.length, 2);
  assert.equal(first[0].endpoint, spaces[0].endpoint);
  assert.notEqual(spaces[0].endpoint, spaces[1].endpoint);
  assert.notEqual(spaces[0].tokenDigest, spaces[1].tokenDigest);
  const raw = readFileSync(join(runtime.rootDir, 'control/spaces.json'), 'utf8');
  for (const space of spaces) {
    assert.equal(space.fault, undefined);
    assert.match(space.endpoint, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert.ok(space.requestTimeoutMs >= 30000);
    for (const file of ['memory/daily', 'memory/digest', 'queue', 'hot/rules.json', 'hot/persona.json', 'hot/public.json']) {
      assert.ok(existsSync(join(space.dataDir, file)));
    }
    const token = readFileSync(space.tokenFile, 'utf8').trim();
    assert.ok(token.length >= 32 && !raw.includes(token) && !raw.includes(space.tokenDigest));
  }
  assert.deepEqual(await planSpaces(config, {}, runtime), spaces);
});

test('trusted identities only; prefix, subagent, false cwd and junction boundaries', async t => {
  const { mount, execute, primary, secondary, session, dirs, calls, events, options } = fixture(t);
  await mount();
  await assert.rejects(execute(secondary, { cwd: primary.header.cwd }), /denied/);
  assert.equal(calls.length, 0);
  assert.equal(await execute(secondary, { queries: ['more'] }), 'project-b');
  assert.deepEqual(calls[0].body.queries, ['owner', 'more']);
  assert.equal(await execute(primary), 'default');
  for (const value of [undefined, { ...primary }, { ...secondary, header: primary.header }]) {
    await assert.rejects(execute(value), /Unregistered/);
    assert.equal(events.get('session/event')(value, { type: 'turn/start' }).ok, false);
  }
  const child = session('child', secondary.header.cwd, { origin: 'subagent' });
  await assert.rejects(execute(child), /rootAgentsOnly/);
  await assert.rejects(execute(child, {}, 'steno_hot'), /rootAgentsOnly/);
  const redirect = join(dirs('a'), 'link');
  symlinkSync(dirs('ab'), redirect, 'junction');
  await assert.rejects(execute(session('link', redirect)), /Redirected/);
  assert.equal(calls.length, 2);
  options.rootAgentsOnly = false;
  await events.get('loader/volatile-update')();
  assert.equal(await execute(child), 'project-b');
});

test('no shared reads by default, directional explicit grants only; never write or fail over', async t => {
  const { rows, mount, execute, primary, secondary, tools, calls, events } = fixture(t);
  let offline = false;
  await mount(id => offline && id === 'default' ? new Response('', { status: 401 }) : undefined);
  const exposes = () => [...tools.values()].filter(tool => tool.parameters.readSpace).map(tool => tool.name);
  assert.deepEqual(exposes(), []);
  const read = { readSpace: 'project-b' };
  await assert.rejects(execute(primary, read), /denied/);
  rows[0].sharedReadSpaces = ['project-b'];
  await events.get('loader/volatile-update')();
  assert.deepEqual(exposes(), ['steno_search', 'steno_find', 'steno_list', 'steno_load']);
  assert.equal(await execute(primary, read), 'project-b');
  assert.deepEqual(calls.map(c => c.space), ['default', 'project-b']);
  await assert.rejects(execute(secondary, { readSpace: 'default' }), /denied/);
  for (const tool of ['steno_write', 'steno_hot']) await assert.rejects(execute(primary, read, tool), /denied/);
  assert.equal(calls.length, 2);
  offline = true;
  await assert.rejects(execute(primary, read), /default.*401/);
  assert.equal(calls.length, 3);
  assert.equal(calls.at(-1).space, 'default');
});

test('bad settings quarantine only the rejected owner and recover with ordered consecutive saves', async t => {
  const { rows, mount, execute, primary, secondary, options, calls, events, runtime } = fixture(t);
  const registry = await mount();
  const file = join(runtime.rootDir, 'control/spaces.json');
  const before = JSON.parse(readFileSync(file, 'utf8'));
  const update = events.get('loader/volatile-update');
  options.spaces = [rows[0], { ...rows[1], endpoint: rows[0].endpoint }];
  await update();
  const after = JSON.parse(readFileSync(file, 'utf8'));
  assert.deepEqual(after.spaces, before.spaces);
  assert.deepEqual(after.active, ['default']);
  assert.equal(registry.get('project-b').validationError.code, 'DUPLICATE_PORT');
  await assert.rejects(execute(secondary), /project-b.*Duplicate port/);
  assert.equal(calls.length, 0);
  assert.equal(await execute(primary), 'default');
  options.spaces = rows;
  const first = update();
  options.spaces = [rows[0], { ...rows[1], name: 'new' }];
  await Promise.all([first, update()]);
  assert.equal(registry.get('project-b').name, 'new');
  assert.equal(await execute(secondary), 'project-b');
});

test('configuration rejects conflicting roots, identities, names, paths, unsafe overrides and schedules', t => {
  const { rows: [a, b], runtime } = fixture(t);
  for (const extra of [
    { id: 'Default' }, { id: 'NUL' }, { id: '../bad' }, { name: ' ' }, { name: '默认空间' },
    { workspaceDirs: a.workspaceDirs }, { workspaceDirs: ['relative'] }, { dataDir: a.dataDir },
    { tokenFile: a.tokenFile }, { hotDir: a.hotDir }, { endpoint: 'https://example.org' }, { managed: 'false' },
    { sharedReadSpaces: ['unknown'] }, { autoMemoryInterval: 0 }, { dreamCron: '60 3 * * *' },
  ]) assert.throws(() => parseSpaces({ spaces: [a, { ...b, ...extra }] }, {}, runtime));
});

test('auth errors, stale token, malformed responses and timeouts stay on the bound endpoint', async t => {
  const { rows, mount, execute, secondary, calls, options } = fixture(t);
  options.requestTimeoutMs = 500;
  let mode = 'auth';
  await mount((id, { signal }) => {
    if (mode === 'auth') return new Response('denied', { status: 401 });
    if (mode === 'invalid') return new Response('not JSON');
    return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
  });
  await assert.rejects(execute(secondary, {}, 'steno_hot'), /project-b.*401/);
  mode = 'invalid';
  await assert.rejects(execute(secondary), /project-b.*invalid response/);
  mode = 'timeout';
  await assert.rejects(execute(secondary), /project-b.*timed out/);
  writeFileSync(rows[1].tokenFile, 'rotated');
  await assert.rejects(execute(secondary), /project-b.*token changed/);
  assert.equal(calls.length, 3);
  assert.ok(calls.every(c => c.space === 'project-b'));
});

test('explicit shared hot directory requires consent from all owners; links never leak another pool', async t => {
  const { rows, mount, execute, secondary, dirs, runtime } = fixture(t);
  const shared = dirs('common');
  const proposed = rows.map(row => ({ ...row, hotDir: shared }));
  proposed[0].sharedHotDir = true;
  assert.throws(() => parseSpaces({ spaces: proposed }, {}, runtime), /Conflicting/);
  proposed[1].sharedHotDir = true;
  assert.equal(parseSpaces({ spaces: proposed }, {}, runtime).specs[1].hotDir, shared);
  await mount();
  assert.match(await execute(secondary, {}, 'steno_hot'), /project-b/);
  const file = join(rows[1].hotDir, 'rules.json');
  rmSync(file);
  linkSync(join(rows[0].hotDir, 'rules.json'), file);
  await assert.rejects(execute(secondary, {}, 'steno_hot'), error => {
    assert.match(error.message, /project-b.*(Invalid|link)/);
    assert.doesNotMatch(error.message, /default.*〔a〕/);
    return true;
  });
});

test('failed bootstrap leaves a named unavailable space without sending even one fallback request', async t => {
  const { runtime } = fixture(t);
  const registry = new SpaceRegistry({}, { workspaceDir: runtime.rootDir }, {
    ...runtime, env: { STENO_PYTHON: join(runtime.homeDir, 'absent') }, fetchImpl: assert.fail,
  });
  t.after(() => registry.dispose());
  await registry.update();
  const target = registry.get('default');
  await assert.rejects(target.check(), /default.*STENO_PYTHON/);
  assert.equal(target.writer.status().queuedTurns, 0);
});

test('pre-existing single endpoint and token map only to the default space', async t => {
  const { runtime, rows } = fixture(t);
  const { endpoint, hotDir, tokenFile } = rows[0];
  const raw = { endpoint, hotDir, tokenFile, spaces: [{ id: 'default', name: 'renamed' }, { id: 'trial' }] };
  const [old, added] = await planSpaces(raw, {}, runtime);
  assert.equal(old.managed, false);
  assert.equal(old.endpoint, endpoint);
  assert.equal(old.hotDir, hotDir);
  assert.equal(old.tokenFile, tokenFile);
  assert.equal(old.autoMemoryEnabled, false);
  assert.equal(added.managed, true);
  assert.notEqual(added.endpoint, endpoint);
  assert.notEqual(added.tokenDigest, old.tokenDigest);
  assert.notEqual(added.hotDir, hotDir);
});

test('duplicate credentials quarantine only the conflicting row; hard links block both owners', async t => {
  const { rows, mount, execute, primary, secondary, calls, runtime } = fixture(t);
  writeFileSync(rows[1].tokenFile, readFileSync(rows[0].tokenFile));
  const registry = await mount();
  assert.equal(registry.get('project-b').validationError.code, 'DUPLICATE_CREDENTIALS');
  await assert.rejects(execute(secondary), /project-b.*Duplicate space credentials/);
  assert.equal(calls.length, 0);
  assert.equal(await execute(primary), 'default');
  assert.deepEqual(JSON.parse(readFileSync(join(runtime.rootDir, 'control/spaces.json'), 'utf8')).active, ['default']);
  rmSync(rows[1].tokenFile);
  linkSync(rows[0].tokenFile, rows[1].tokenFile);
  const specs = await planSpaces({ spaces: rows }, {}, runtime);
  assert.ok(specs.every(row => /Invalid instance token file/.test(row.fault)));
});
