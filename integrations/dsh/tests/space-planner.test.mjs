import assert from 'node:assert/strict';
import { once } from 'node:events';
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import {
  matchSession, normalizeWorkspaceDir, parseSpaces, planSpaces, previewSpaces, workspaceKey,
} from '../plugins/dsh-steno-plugin/package/lib/space-plan.mjs';

function fixture(t) {
  const homeDir = mkdtempSync(join(tmpdir(), 'steno-plan-'));
  t.after(() => rmSync(homeDir, { recursive: true, force: true, maxRetries: 6 }));
  const runtime = { homeDir, rootDir: join(homeDir, 'private'), baseDir: join(homeDir, 'profile') };
  function folder(name) {
    const directory = join(homeDir, name);
    mkdirSync(directory, { recursive: true });
    return directory;
  }
  const project = { id: 'project', workspaceDirs: [folder('project')] };
  const plan = (...spaces) => planSpaces({ spaces }, {}, runtime);
  const preview = (...spaces) => previewSpaces({ spaces }, {}, runtime);
  const live = specs => { runtime.runningSpaces = new Map(specs.map(space => [space.id, space])); };
  return { runtime, folder, project, plan, preview, live };
}

function owner(spaces, cwd) {
  const session = { id: 'registered', header: { cwd } };
  return matchSession(spaces, session, new Map([[session.id, session]]));
}

test('preview validates real directories and rejected rows consume no paths or credentials', t => {
  const { runtime, project, folder, preview } = fixture(t);
  const root = project.workspaceDirs[0];
  const link = join(runtime.homeDir, 'alias');
  symlinkSync(root, link, 'junction');
  assert.equal(workspaceKey(normalizeWorkspaceDir(root + '/.')), workspaceKey(root));
  if (process.platform === 'win32') assert.equal(workspaceKey(root.toUpperCase()), workspaceKey(root));
  assert.throws(() => normalizeWorkspaceDir(link), /Redirected/);
  const second = folder('second');
  const missing = join(runtime.homeDir, 'missing');
  const rows = [
    { id: 'broken', name: 'project', workspaceDirs: [root, missing] },
    { id: 'alias', workspaceDirs: [link] },
    { id: 'malformed', workspaceDirs: second },
    { id: 'damaged', autoMemoryInterval: -1 },
    { id: 'invalid-1', workspaceDirs: [second] },
    null,
    project,
  ];
  const specs = preview(...rows);
  assert.deepEqual(specs.filter(s => !s.invalidConfig).map(s => s.id), ['default', 'invalid-1', 'project']);
  assert.equal(new Set(specs.map(s => s.id)).size, specs.length);
  assert.equal(specs.find(s => s.id === 'broken').validationError.code, 'INVALID_WORKSPACE');
  assert.equal(owner(specs, root).id, 'project');
  assert.equal(owner(specs, second).id, 'invalid-1');
  assert.equal(existsSync(runtime.rootDir), false);
  assert.equal(existsSync(missing), false);
  assert.throws(() => parseSpaces({ spaces: rows }, {}, runtime), /broken/);
});

test('volatile row values never coerce a malformed field to an operational default', t => {
  const { project, preview } = fixture(t);
  for (const [field, invalid] of Object.entries({
    name: 1, managed: null, autoMemoryEnabled: null, autoDreamEnabled: null, sharedHotDir: null,
    autoMemoryInterval: null, autoMemoryRetryMs: null, dreamCron: false, sharedReadSpaces: null,
    endpoint: 0, dataDir: [], hotDir: false, tokenFile: 0, workspaceDirs: null,
  })) {
    const [primary, failed] = preview({ ...project, [field]: invalid });
    assert.equal(primary.id, 'default');
    assert.equal(failed.invalidConfig, true, field);
  }
});

test('incumbents win independently of row order and rejected roots never fall through', async t => {
  const { project, folder, plan, live } = fixture(t);
  const siblings = { id: 'siblings', workspaceDirs: [folder('siblings')] };
  const original = await plan(project, siblings);
  live(original);
  const primary = original[0];
  const a = folder('a'), b = folder('b'), c = folder('c'), d = folder('d');
  const rows = await plan(
    { id: 'alias', workspaceDirs: [a, ...project.workspaceDirs] },
    { id: 'project', workspaceDirs: [b] },
    { id: 'conflict', workspaceDirs: [c], endpoint: primary.endpoint },
    { id: 'overlap', workspaceDirs: [d], dataDir: original[1].dataDir },
    project, siblings, { id: 'default' },
  );
  for (const s of original) assert.deepEqual(rows.find(row => row.id === s.id), s);
  assert.equal(owner(rows, project.workspaceDirs[0]).id, project.id);
  assert.equal(owner(rows, a).validationError.code, 'DUPLICATE_WORKSPACE');
  assert.equal(owner(rows, b).invalidConfig, true);
  assert.equal(owner(rows, c).validationError.code, 'DUPLICATE_PORT');
  assert.equal(owner(rows, d).validationError.code, 'CONFLICTING_PATHS');
  for (const row of rows.filter(s => s.invalidConfig)) {
    assert.equal(row.tokenFile, '');
    assert.equal(row.endpoint, '');
    assert.doesNotMatch(JSON.stringify(row.validationError), /127\.0\.0\.1|:\d+|instance-token/);
  }
});

test('active typo recovery cannot grant access from history, malformed rows or changed data paths', async t => {
  const { project, plan, live, runtime, folder } = fixture(t);
  const root = project.workspaceDirs[0];
  const original = await plan(project);
  live(original);
  const typo = join(runtime.homeDir, 'missing');
  const submitted = { ...project, workspaceDirs: [typo] };
  const rows = await plan(submitted);
  assert.deepEqual(owner(rows, root), original[1]);
  assert.equal(rows.find(s => s.invalidConfig).requestedId, project.id);
  assert.equal(owner(rows, folder('missing')).invalidConfig, true);
  assert.equal(owner(await plan(null), root).invalidConfig, true);
  live([]);
  assert.equal(owner(await plan(null), root).invalidConfig, true, 'anonymous row still blocked on cold start');
  live(original);
  assert.equal(owner(await plan({ ...project, workspaceDirs: {} }), root).invalidConfig, true);
  const other = join(runtime.homeDir, 'second-typo');
  const changed = { ...project, workspaceDirs: [other], dataDir: join(runtime.homeDir, 'other') };
  assert.equal(owner(await plan(changed), root).invalidConfig, true);
  live([]);
  assert.equal(owner(await plan({ ...project, workspaceDirs: [other] }), root).invalidConfig, true);
  assert.deepEqual(owner(await plan(project), root), original[1]);
  assert.equal(owner(await plan(), root).id, 'default', 'an explicit removal is not a malformed row');
});

test('a corrupt assignment row or credential does not invalidate a healthy sibling on restart', async t => {
  const { runtime, project, plan, folder } = fixture(t);
  const third = { id: 'third', workspaceDirs: [folder('other')] };
  const before = await plan(project, third);
  const file = join(runtime.rootDir, 'control', 'spaces.json');
  const state = JSON.parse(readFileSync(file, 'utf8'));
  state.spaces[1].endpoint = 'invalid';
  state.spaces.unshift(null);
  writeFileSync(file, JSON.stringify(state));
  const after = await plan(project, third);
  assert.deepEqual(after.filter(row => !row.invalidConfig), [before[0], before[2]]);
  assert.equal(owner(after, project.workspaceDirs[0]).invalidConfig, true);
  writeFileSync(before[1].tokenFile, '');
  const corrected = { ...project, endpoint: before[1].endpoint };
  const empty = await plan(corrected, third);
  assert.deepEqual(empty.filter(row => !row.invalidConfig), [before[0], before[2]]);
  assert.match(owner(empty, project.workspaceDirs[0]).fault, /token/i);
});

test('an occupied managed port blocks only that library; no probe request, port drift or token rotation', async t => {
  const { project, plan, live } = fixture(t);
  const original = await plan(project);
  const space = original[1];
  const token = readFileSync(space.tokenFile, 'utf8');
  const server = createServer(() => assert.fail('must not connect to foreign services'));
  server.listen(Number(new URL(space.endpoint).port), '127.0.0.1');
  await once(server, 'listening');
  try {
    const blocked = await plan(project);
    assert.deepEqual(blocked[0], original[0]);
    assert.equal(blocked[1].validationError.code, 'DUPLICATE_PORT');
    assert.equal(blocked[1].endpoint, space.endpoint);
    live([{ ...space, backend: { assertRunning() {} } }]);
    assert.deepEqual(await plan(project), original);
    live([]);
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
  assert.deepEqual(await plan(project), original);
  assert.equal(readFileSync(space.tokenFile, 'utf8'), token);
});
