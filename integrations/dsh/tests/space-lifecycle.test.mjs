import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { apply, memoryPanel } from '../index.mjs';

test('settings-check: a host directory disappearing after render is blocked before saving', async t => {
  const { folder, hostRows, registry } = await fixture(t);
  const directory = folder('mistyped-project');
  hostRows.push({ id: 'host-project', path: directory, title: '次空间' });
  const before = await registry.overview();
  const calls = [];
  const rpc = {
    async call(base, method, payload) {
      calls.push(structuredClone({ base, method, payload }));
      const name = method.split('/')[1];
      assert.ok(['overview', 'validateWorkspace', 'setIndependent'].includes(name));
      return { ok: true, value: await registry[name](payload.args.input) };
    },
  };
  let plugin, card, renderer;
  vm.runInNewContext(readFileSync(new URL('../client.js', import.meta.url), 'utf8'), {
    AbortController, window: { __ModuleLoader__: { load(entry) { plugin = entry; } } },
  });
  const snapshot = { status: 'ready', value: {}, user: {}, revision: 7, writable: true };
  const scope = {
    getSnapshot: () => snapshot,
    subscribe: () => () => {},
  };
  plugin.factory(() => React).apply({
    get: name => name === 'connection' ? { rpc } : undefined,
    configForms: { get: () => scope, whileServed: (_, show) => show() },
    slots: {
      inject: (_, render) => render(),
      register(options, component) { if (options.name === 'plugins.row.config') card = component; },
    },
    effect: fn => fn(),
  });
  await act(async () => { renderer = create(React.createElement(card, { view: 'page' })); });
  t.after(() => act(() => renderer.unmount()));
  const toggle = () => renderer.root.findByProps({ role: 'switch', 'aria-label': '次空间 独立记忆' });
  assert.equal(toggle().props.disabled, false);
  rmdirSync(directory);
  await act(async () => { toggle().props.onChange(); });
  assert.deepEqual(calls, [
    { base: '/api', method: 'stenoWorkspaces/overview', payload: { args: { input: {} } } },
    { base: '/api', method: 'stenoWorkspaces/validateWorkspace', payload: { args: { input: { directory } } } },
  ]);
  const error = renderer.root.findByProps({ role: 'alert', 'data-testid': 'steno-workspace-error' });
  assert.match(error.children.join(''), /目录无效/);
  assert.equal(toggle().props.checked, false);
  const after = await registry.overview();
  assert.equal(after.revision, before.revision);
  assert.deepEqual(after.spaces, before.spaces);
  assert.equal(existsSync(directory), false);
  const refresh = renderer.root.findByProps({ className: 'steno-ws-btn' });
  await act(async () => { refresh.props.onClick(); });
  assert.equal(toggle().props.disabled, true, 'the missing folder is also rejected on initial validation');
  assert.equal(calls.at(-1).method, 'stenoWorkspaces/overview');
});

async function fixture(t, intercept) {
  const root = mkdtempSync(join(tmpdir(), 'steno-lifecycle-'));
  const sessions = new Map(), tools = new Map(), events = new Map();
  const calls = [], destinations = new Map();
  function folder(name) {
    const path = join(root, name);
    mkdirSync(path, { recursive: true });
    return path;
  }
  function external(id) {
    folder(id + '/memory/digest');
    const endpoint = 'http://127.0.0.1:' + (27121 + destinations.size);
    const token = randomBytes(32).toString('hex');
    destinations.set(endpoint, { id, token });
    const tokenFile = join(folder(id + '/control'), 'instance-token');
    writeFileSync(tokenFile, token);
    return {
      id, managed: false, workspaceDirs: [folder('project/' + id)], dataDir: join(root, id),
      hotDir: folder(id + '/hot'), endpoint, tokenFile, autoMemoryEnabled: true, autoMemoryInterval: 1,
    };
  }
  const primary = external('default'), project = external('project-b');
  const hostRows = [];
  const options = { workspaceDir: join(root, 'private'), spaces: [primary, project], enableMemoryPanel: false };
  let registry;
  async function mount() {
    await events.get('dispose')?.();
    sessions.clear();
    await apply({
      sessions, on: (key, fn) => events.set(key, fn),
      get: key => key === 'workspaceRegistry' ? { list: () => hostRows } : undefined,
      provide: (key, value) => { if (key === 'stenoMemory') registry = value.registry; },
      tools: { register: tool => tools.set(tool.name, tool) },
      logger: { error() {}, info() {}, warn() {} },
    }, options, {
      homeDir: root, baseDir: join(root, 'profile'), env: {}, defineTool: tool => tool,
      spawnImpl: () => assert.fail('external spaces cannot launch a worker'),
      async fetchImpl(url, req) {
        const { origin, pathname } = new URL(url);
        const target = destinations.get(origin);
        const authenticated = Boolean(target && req.headers['X-ReMe-API-Token'] === target.token);
        const call = { job: pathname.slice(1), id: target?.id, body: JSON.parse(req.body), authenticated };
        calls.push(call);
        assert.equal(req.redirect, 'error');
        assert.ok(authenticated);
        await intercept?.(call);
        if (call.job === 'write_create_only') {
          const { name, description, content, path } = call.body;
          const text = ['---', 'name: ' + name, 'description: ' + description, '---', '', content, ''].join('\n');
          writeFileSync(join(root, target.id, 'memory', path), text, { flag: 'wx' });
        }
        if (call.job === 'load') {
          const answer = readFileSync(join(root, target.id, 'memory', call.body.path), 'utf8');
          return Response.json({ success: true, answer, metadata: { path: call.body.path } });
        }
        return Response.json({ success: true, answer: target.id, metadata: { health: { healthy: true } } });
      },
    });
    return registry;
  }
  function session(id, cwd = project.workspaceDirs[0]) {
    const value = { id, header: { id, cwd } };
    sessions.set(id, value);
    return value;
  }
  function announce(id) {
    const value = session(id);
    events.get('session/created')(value);
    return value;
  }
  const execute = (session, name = 'steno_search', input = { query: session.id }) =>
    tools.get(name).execute(input, { agent: { session } });
  function update(...spaces) {
    options.spaces = spaces;
    return events.get('loader/volatile-update')();
  }
  function beginTurn(session, content) {
    let seq = 0;
    const emit = (type, data) => events.get('session/event')(session, { type, data, seq: seq++ });
    emit('turn/start', { turn: 1 });
    emit('user/message', { source: { kind: 'user' }, content });
    return () => {
      emit('assistant/message', { message: { content: 'reply' } });
      return emit('turn/end', { turn: 1, reason: { kind: 'completed' } });
    };
  }
  t.after(async () => {
    await events.get('dispose')?.();
    rmSync(root, { recursive: true, force: true, maxRetries: 8 });
    assert.ok(calls.every(c => c.authenticated), 'request to unknown endpoint or with wrong credentials');
  });
  return {
    root, folder, primary, project, external, hostRows, calls, session, announce, execute, beginTurn, update, mount,
    registry: await mount(),
  };
}

function assertError(result) {
  assert.equal(result.ok, false);
  assert.ok(result.error.code && result.error.message && result.error.field);
}

test('settings-check: legacy typo is quarantined; old and fresh default/B sessions stay live', async t => {
  const { root, folder, registry, primary, project, update, session, execute, calls } = await fixture(t);
  const typo = join(root, 'mistyped-project');
  const duplicate = await registry.validateWorkspace({ directory: project.workspaceDirs[0], spaceId: primary.id });
  assertError(duplicate);
  assert.equal(duplicate.error.code, 'DUPLICATE_WORKSPACE');
  for (const directory of ['', 'relative', project.tokenFile, typo]) {
    assertError(await registry.validateWorkspace({ directory }));
    assertError(await registry.setIndependent({ directory, enabled: true }));
  }
  assert.equal(existsSync(typo), false, 'validation must not create a missing directory');
  const a = folder('project/default/sub'), b = folder('project/project-b/sub');
  const pair = suffix => [session('a' + suffix, a), session('b' + suffix, b)];
  const existing = pair('existing');
  let successes = 0;
  async function check(sessions) {
    assert.deepEqual(await Promise.all(sessions.map(s => execute(s))), ['default', 'project-b']);
    successes += 2;
  }
  await check(existing);
  // Deliberately bypass the new UI preflight, as a malformed loader update still can.
  const pending = update(primary, { ...project, workspaceDirs: [typo] });
  await Promise.all([pending, check(existing), check(pair('during'))]);
  const view = await registry.overview({ sessionId: existing[1].id });
  assert.equal(view.activeSessionSpace.id, project.id);
  const invalid = view.spaces.filter(row => row.spaceStatus === 'invalid_config');
  assert.equal(invalid.length, 1);
  assert.ok(invalid[0].validationError?.message);
  assert.deepEqual(view.spaces.filter(row => row.spaceStatus === 'ready').map(row => row.id).sort(),
    ['default', 'project-b']);
  for (let i = 0; i < 10; i++) await Promise.all([check(existing), check(pair(i))]);
  // Once the mistyped folder exists, routing must still be blocked until validated.
  folder('mistyped-project');
  const before = calls.length;
  await assert.rejects(execute(session('typo', typo)), /invalid|ENOENT/i);
  assert.equal(calls.length, before);
  const during = successes - 2;
  await update(primary, project);
  await check(existing);
  assert.equal(calls.filter(c => c.job === 'search').length, successes);
  t.diagnostic('Invalid update and quarantine: ' + during + '/' + during +
    ' default/B searches succeeded; 0 requests from the invalid route. Both healthy before/after.');
});

test('invalid directory on cold start cannot grant old access from history or reroute to default', async t => {
  const { root, primary, project, update, session, execute, calls, mount } = await fixture(t);
  assert.equal(await execute(session('old')), project.id);
  await update(primary, { ...project, workspaceDirs: [join(root, 'missing')] });
  await mount();
  assert.equal(await execute(session('ok', primary.workspaceDirs[0])), 'default');
  const before = calls.length;
  for (const id of ['old', 'new']) await assert.rejects(execute(session(id)), /project-b|invalid/i);
  assert.equal(calls.length, before);
  await update(primary, project);
  assert.equal(await execute(session('old')), project.id);
});

test('a conflicting or malformed third row never steals a binding or drops healthy traffic', async t => {
  const { external, registry, primary, project, update, session, execute, calls } = await fixture(t);
  const third = external('project-c');
  const a = session('one', primary.workspaceDirs[0]), b = session('two');
  for (const [index, extra] of [
    { endpoint: primary.endpoint }, { autoMemoryInterval: -1 }, { dataDir: project.dataDir },
    { workspaceDirs: [...third.workspaceDirs, ...project.workspaceDirs] },
  ].entries()) {
    const pending = update(primary, project, { ...third, ...extra });
    const answers = await Promise.all([execute(a), execute(b), pending]);
    assert.deepEqual(answers.slice(0, 2), ['default', 'project-b']);
    const snapshot = await registry.overview({ sessionId: b.id });
    const failed = snapshot.spaces.find(row => row.id === third.id);
    assert.equal(failed.spaceStatus, 'invalid_config');
    assert.ok(failed.validationError.code);
    assert.doesNotMatch(JSON.stringify(snapshot), /"(endpoint|tokenFile|authToken|tokenDigest|dreamCron|autoMemoryRetryMs)":/);
    const count = calls.length;
    const c = session('bad-' + index, third.workspaceDirs[0]);
    await assert.rejects(execute(c), /project-c/);
    assert.equal((await memoryPanel.createGatewayLogic(registry).search({ space: third.id, query: 'bad' })).ok, false);
    assert.equal(calls.length, count);
    assert.equal(await execute(session('new-b-' + index)), project.id);
    assert.equal(await execute(session('new-a-' + index, primary.workspaceDirs[0])), primary.id);
  }
});

test('a host-listed nested workspace is distinct; an ordinary subdirectory inherits the matching root', async t => {
  const { project, folder, hostRows, mount, session, execute } = await fixture(t);
  const child = folder('project/project-b/standalone');
  const subdir = folder('project/project-b/source');
  for (const [id, path] of [['parent', project.workspaceDirs[0]], ['child', child]]) {
    hostRows.push({ id, path, title: '同名项目', sessionIds: [], getSessionHeaders: () => [] });
  }
  const registry = await mount();
  const inside = session('inside', child);
  assert.equal((await registry.validateWorkspace({ directory: child })).ok, true);
  assert.equal(await execute(inside), 'default');
  assert.equal(await execute(session('subdir', subdir)), project.id);
  assert.equal(await execute(session('owner')), project.id);
  const view = await registry.overview({ sessionId: inside.id });
  const current = view.workspaces.find(row => row.key === view.currentWorkspaceKey);
  assert.equal(current.directory, child);
  assert.equal(current.independentEnabled, false);
  assert.equal(view.activeSessionSpace.id, 'default');
  hostRows[0].title = '项目改名';
  const renamed = await registry.overview({ workspaceId: 'parent' });
  const parent = renamed.workspaces.find(row => row.key === renamed.currentWorkspaceKey);
  assert.equal(parent.name, hostRows[0].title);
  assert.equal(parent.spaceId, project.id);
  assert.equal(renamed.spaces.length, 2);
});

test('using a different backend under the same ID cannot repoint a previously bound session', async t => {
  const { primary, project, external, session, execute, update, calls } = await fixture(t);
  const old = session('pinned');
  assert.equal(await execute(old), project.id);
  const replacement = external('replacement');
  await update(primary, { ...replacement, id: project.id, workspaceDirs: project.workspaceDirs });
  const count = calls.length;
  await assert.rejects(execute(old), /Original Steno session space unavailable/);
  assert.equal(calls.length, count);
  assert.equal(await execute(session('new-owner')), replacement.id);
  await update(primary, project);
  assert.equal(await execute(old), project.id);
});

test('switch while search, write, auto_memory and a partial turn are in flight; restart and resume', async t => {
  let release, started;
  const blocked = new Promise(resolve => { release = resolve; });
  const arrivals = new Promise(resolve => { started = resolve; });
  const jobs = new Set(['search', 'write_create_only', 'auto_memory']);
  const f = await fixture(t, async call => {
    if (call.id === 'project-b' && jobs.delete(call.job)) {
      if (!jobs.size) started();
      await blocked;
    }
  });
  const { project, session, execute, calls, beginTurn, registry } = f;
  const directory = project.workspaceDirs[0];
  const old = session('old');
  const notStarted = f.announce('unstarted');
  const endTurn = beginTurn(session('mid-turn'), 'retained-private');
  const requests = Promise.all([
    execute(old), execute(old, 'steno_write', {
      name: 'marker', path: 'digest/old.md', description: 'in flight', content: 'private-write',
    }),
    beginTurn(old, 'inflight-private')(),
  ]);
  let timer;
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(jobs.size ? 'Missing requests: ' + [...jobs] : 'Blocked switch')), 5000);
    });
    await Promise.race([arrivals, deadline]);
    const receipt = await Promise.race([registry.setIndependent({ directory, enabled: false }), deadline]);
    assert.equal(receipt.ok, true);
    assert.equal(receipt.spaceId, project.id);
    assert.equal(receipt.effectiveFrom, 'new_session');
    assert.equal(receipt.existingSessionsUnchanged, true);
  } finally {
    clearTimeout(timer);
    release();
  }
  const [found, written] = await requests;
  assert.equal(found, project.id);
  assert.equal(JSON.parse(written).scope, project.id);
  assert.equal(JSON.parse(written).verified, true);
  assert.deepEqual(calls.filter(c => c.job === 'load').map(c => c.id), [project.id]);
  await endTurn();
  const fresh = session('fresh');
  assert.equal(await execute(old), project.id);
  assert.equal(await execute(notStarted), project.id);
  assert.equal(await execute(fresh), 'default');
  await beginTurn(fresh, 'shared-turn')();
  const panel = memoryPanel.createGatewayLogic(registry);
  assert.equal((await panel.search({ space: 'default', query: 'browse-other' })).answer, 'default');
  assert.equal((await registry.activeSession({ sessionId: old.id })).activeSessionSpace.id, project.id);
  const snapshot = await registry.overview({ sessionId: old.id });
  assert.equal(snapshot.activeSessionSpace.id, project.id);
  const paused = snapshot.spaces.find(s => s.id === project.id);
  assert.equal(paused.spaceStatus, 'paused');
  assert.equal(paused.autoMemoryEnabled, true);
  assert.equal(paused.autoMemoryState, 'paused_by_switch');
  assert.equal(paused.pendingCount, 1);
  assert.doesNotMatch(JSON.stringify(calls), /retained-private/);
  const restored = await f.mount();
  const oldAgain = session(old.id), freshAgain = session(fresh.id);
  assert.equal(await execute(oldAgain), project.id);
  assert.equal(await execute(freshAgain), 'default');
  assert.doesNotMatch(JSON.stringify(calls), /retained-private/);
  const reopened = await restored.setIndependent({ directory, enabled: true });
  assert.equal(reopened.ok, true);
  assert.equal(reopened.restored, true);
  assert.equal(reopened.spaceId, project.id);
  await restored.get(project.id).writer.flush();
  assert.equal(await execute(freshAgain), 'default');
  assert.equal(await execute(session('after-reopen')), project.id);
  const deliveries = calls.filter(c => c.job === 'auto_memory');
  assert.deepEqual(deliveries.map(c => [c.id, c.body.messages[0].content[0].text]), [
    [project.id, 'inflight-private'], ['default', 'shared-turn'], [project.id, 'retained-private'],
  ]);
  assert.deepEqual(calls.filter(c => c.job === 'write_create_only').map(c => c.id), [project.id]);
});

test('two simultaneous settings commits must not both consume the same revision', async t => {
  const { project, registry } = await fixture(t);
  const { revision } = await registry.overview();
  const [first, stale] = await Promise.all([
    registry.setIndependent({ directory: project.workspaceDirs[0], enabled: false, revision }),
    registry.setAutoMemory({ spaceId: project.id, enabled: false, revision }),
  ]);
  assert.equal(first.ok, true);
  assert.notEqual(first.revision, revision);
  assertError(stale);
  assert.equal(stale.error.code, 'STALE_REVISION');
  const view = await registry.overview();
  assert.equal(view.revision, first.revision);
  const row = view.spaces.find(s => s.id === project.id);
  assert.equal(row.autoMemoryEnabled, true);
  assert.equal(row.autoMemoryState, 'paused_by_switch');
});

test('auto-memory opt-out survives an independent switch cycle and restart, without changing session ownership', async t => {
  const { registry, project, mount, beginTurn, calls, session, execute } = await fixture(t);
  const directory = project.workspaceDirs[0];
  const spaceId = project.id;
  const old = session('no-auto');
  assert.equal(await execute(old), spaceId);
  assert.equal((await registry.setAutoMemory({ spaceId, enabled: false })).ok, true);
  assert.equal(await execute(old), spaceId);
  await beginTurn(old, 'not-collected')();
  assert.equal((await registry.setIndependent({ directory, enabled: false })).ok, true);
  const second = await mount();
  assert.equal((await second.setIndependent({ directory, enabled: true })).ok, true);
  const snapshot = await second.overview({ sessionId: session('reopened').id });
  const own = snapshot.spaces.find(s => s.id === spaceId);
  assert.equal(own.autoMemoryEnabled, false);
  assert.equal(own.autoMemoryState, 'disabled');
  assert.equal(own.pendingCount, 0);
  assert.equal(snapshot.spaces.find(s => s.id === 'default').autoMemoryEnabled, true);
  assert.equal((await second.setAutoMemory({ spaceId, enabled: true })).ok, true);
  await beginTurn(session('enabled'), 'now-collected')();
  assert.equal(calls.filter(c => c.job === 'auto_memory').length, 1);
  assert.match(JSON.stringify(calls), /now-collected/);
  assert.doesNotMatch(JSON.stringify(calls), /not-collected/);
});

test('legacy multi-root queues cannot be paused for one owner at the expense of another', async t => {
  const { project, primary, registry, folder, update, session, execute } = await fixture(t);
  const directory = project.workspaceDirs[0];
  const sibling = folder('project/sibling');
  await update(primary, { ...project, workspaceDirs: [directory, sibling] });
  const result = await registry.setIndependent({ directory, enabled: false });
  assert.equal(result.error.code, 'SHARED_BINDING');
  const view = await registry.overview();
  assert.equal(view.workspaces.find(row => row.directory === sibling).switchError.code, 'SHARED_BINDING');
  assert.equal(await execute(session('original')), project.id);
  assert.equal(await execute(session('sibling', sibling)), project.id);
  assert.equal(registry.get(project.id).writer.status().autoMemoryState, 'running');
});

test('status reports external transport failures without probing other libraries, and recovers', async t => {
  let offline = true;
  const { registry, primary, session, execute, calls } = await fixture(t, call => {
    if (call.id !== primary.id && offline) throw new Error('do not forward backend text');
  });
  const current = session('current');
  await assert.rejects(execute(current), /project-b/);
  const view = await registry.overview({ sessionId: current.id });
  assert.equal(view.activeSessionSpace.spaceStatus, 'offline');
  assert.equal(view.spaces.find(row => row.id === primary.id).spaceStatus, 'ready');
  assert.doesNotMatch(JSON.stringify(view), /do not forward/);
  assert.equal(calls.length, 1);
  offline = false;
  const checked = await registry.overview({ sessionId: current.id, probe: true });
  assert.equal(checked.activeSessionSpace.spaceStatus, 'ready');
  assert.deepEqual(calls.map(call => call.job), ['search', 'health_check', 'health_check']);
  const panel = memoryPanel.createGatewayLogic(registry);
  assert.doesNotMatch(JSON.stringify(panel.spaces()), /127\.0\.0\.1:|instance-token/);
});
