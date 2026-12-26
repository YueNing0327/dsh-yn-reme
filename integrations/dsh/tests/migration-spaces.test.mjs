import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../scripts/migrate-spaces.mjs', import.meta.url));
const read = file => JSON.parse(readFileSync(file, 'utf8'));

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'steno-migration-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const path = name => join(root, name);
  const spaces = ['first', 'second'].map((id, index) => {
    const dataDir = path(id);
    const workspace = path('workspace-' + id);
    for (const dir of ['memory/daily', 'memory/digest', 'hot', 'control', 'queue']) {
      mkdirSync(join(dataDir, dir), { recursive: true });
    }
    mkdirSync(workspace);
    writeFileSync(join(dataDir, 'control', 'instance-token'), randomBytes(32).toString('hex'));
    writeFileSync(join(dataDir, 'memory', 'digest', 'same.md'), 'private note text ' + id);
    writeFileSync(join(dataDir, 'queue', 'ready-test.json'), '{}');
    return { id, name: '空间' + index, managed: false, dataDir, workspaceDirs: [workspace],
      autoMemoryEnabled: true, endpoint: 'http://127.0.0.1:' + (18001 + index) };
  });
  const args = ['plan.json', 'config.json', 'receipt.json', 'copy'].map(path);
  const [plan, config, receipt, copy] = args;
  const run = (mode, status = 0) => {
    if (mode !== 'rollback') writeFileSync(plan, JSON.stringify({ spaces }));
    const fields = mode === 'rollback' ? [receipt] : args.slice(0, mode === 'apply' ? 3 : 4);
    const proc = spawnSync(process.execPath, [script, mode, ...fields], { encoding: 'utf8' });
    assert.equal(proc.status, status, proc.stderr);
    const message = proc.stderr + proc.stdout + (existsSync(receipt) ? readFileSync(receipt, 'utf8') : '');
    assert.doesNotMatch(message, /private note text|same\.md|private setting/);
    for (const { dataDir } of spaces) {
      const token = readFileSync(join(dataDir, 'control', 'instance-token'), 'utf8');
      assert.equal(message.includes(token), false);
    }
    if (status === 1) return proc.stderr;
    return JSON.parse(proc.stdout);
  };
  return { spaces, config, receipt, copy, run, path };
}

test('clone: every original byte survives, isolated test endpoints and writes, idempotent rollback', t => {
  const { spaces, config, copy, run } = fixture(t);
  const result = run('clone');
  assert.equal(result.sourceVerified, true);
  assert.equal(result.cloneVerified, true);
  assert.deepEqual(result.spaces.map(space => space.files), [3, 3]);
  const cloned = read(config).spaces;
  assert.equal(new Set(cloned.map(item => item.endpoint)).size, 2);
  for (const [index, space] of cloned.entries()) {
    assert.equal(space.dataDir, join(copy, spaces[index].id));
    assert.equal(space.managed, false);
    assert.ok(spaces.every(original => space.endpoint !== original.endpoint));
    assert.equal(space.hotDir, join(space.dataDir, 'hot'));
    assert.equal(space.tokenFile, join(space.dataDir, 'control', 'instance-token'));
    for (const file of ['queue/ready-test.json', 'memory/digest/same.md', 'control/instance-token']) {
      assert.deepEqual(readFileSync(join(space.dataDir, file)), readFileSync(join(spaces[index].dataDir, file)));
    }
    assert.ok(existsSync(join(space.dataDir, 'memory/daily')));
    writeFileSync(join(space.dataDir, 'memory/digest/same.md'), 'test only');
  }
  assert.equal(run('rollback').sourceVerified, true);
  assert.equal(existsSync(config), false);
  assert.equal(run('rollback').configRestored, true);
  assert.equal(readFileSync(join(copy, 'first/memory/digest/same.md'), 'utf8'), 'test only');
});

test('apply: exact restoration including whitespace, protect user-added notes and report drift', t => {
  const { spaces, config, run } = fixture(t);
  const bytes = Buffer.from('{\r\n  "legacy": "private setting"\r\n}\r\n');
  writeFileSync(config, bytes);
  assert.equal(run('apply').sourceVerified, true);
  assert.equal(read(config).spaces[1].endpoint, spaces[1].endpoint);
  const note = join(spaces[1].dataDir, 'memory/digest/created.md');
  writeFileSync(note, 'new user note');
  const rollback = run('rollback', 2);
  assert.equal(rollback.configRestored, true);
  assert.equal(rollback.sourceVerified, false);
  assert.equal(rollback.spaces[1].added, 1);
  assert.deepEqual(readFileSync(config), bytes);
  assert.equal(readFileSync(note, 'utf8'), 'new user note');
});

test('rollback refuses concurrent config edits and a damaged backup', t => {
  const { config, receipt, run } = fixture(t);
  writeFileSync(config, '{}');
  run('apply');
  const applied = readFileSync(config);
  writeFileSync(config, '{"newValue":true}');
  assert.match(run('rollback', 1), /changed/);
  assert.equal(read(config).newValue, true);
  writeFileSync(config, applied);
  writeFileSync(receipt + '.before', 'bad backup');
  assert.match(run('rollback', 1), /backup/);
  assert.deepEqual(readFileSync(config), applied);
});

test('reject ambiguous or redirected spaces before touching the configuration', t => {
  const { spaces, config, run, path } = fixture(t);
  const [a, b] = spaces;
  for (const [name, value] of Object.entries({
    id: 'FIRST', endpoint: a.endpoint, workspaceDirs: a.workspaceDirs, dataDir: a.dataDir,
    tokenFile: join(a.dataDir, 'control', 'instance-token'), hotDir: join(a.dataDir, 'hot'),
    sharedReadSpaces: [a.id], managed: true, dreamCron: 'bad', autoMemoryInterval: 5001,
  })) {
    const previous = b[name];
    b[name] = value;
    run('apply', 1);
    b[name] = previous;
  }
  const outside = path('redirect');
  mkdirSync(outside);
  symlinkSync(resolve(outside), join(a.dataDir, 'memory/link'), 'junction');
  assert.match(run('apply', 1), /redirected/);
  assert.equal(existsSync(config), false);
});

test('legacy five-space example is opt-in and only contains token file references', () => {
  const file = fileURLToPath(new URL('../docs/spaces-migration.example.json', import.meta.url));
  const { spaces } = read(file);
  assert.deepEqual(spaces.map(item => item.id), ['space-1', 'space-2', 'space-3', 'space-4', 'space-5']);
  for (const [index, item] of spaces.entries()) {
    assert.equal(item.endpoint, 'http://127.0.0.1:' + (23001 + index));
    assert.equal(item.managed, false);
    assert.equal(item.autoMemoryEnabled, false);
    assert.equal(item.tokenFile, item.dataDir + '/control/instance-token');
    assert.deepEqual(item.sharedReadSpaces, []);
    assert.equal(Object.hasOwn(item, 'authToken'), false);
  }
});

test('rollback cannot remove a newly created file inside a data root on a misdirected receipt', t => {
  const { spaces, config, receipt, run } = fixture(t);
  run('apply');
  const misplaced = join(spaces[0].dataDir, 'memory', 'do-not-remove.json');
  writeFileSync(misplaced, readFileSync(config));
  writeFileSync(receipt, JSON.stringify({ ...read(receipt), config: misplaced }));
  assert.match(run('rollback', 1), /Invalid migration receipt/);
  assert.ok(existsSync(misplaced));
});
