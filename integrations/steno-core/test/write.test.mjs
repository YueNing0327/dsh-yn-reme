import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { StenoClient } from '../client.mjs';
import { containsCredential, writeNote } from '../write.mjs';

const compact = { title: '项目 / 甲', summary: '合成摘要\r\n第二行' };
const body = '# 项目 / 甲\n\n合成摘要\n第二行';
const hash = createHash('sha256').update(body).digest('hex');
const explicit = {
  path: 'digest/plan-v2.md', content: ' revised\n\n---\nbody', name: 'Plan v2', description: 'Updated',
  metadata: { supersedes_ids: ['digest/plan-v1.md'], five4_op: 'correct', five4_item: 'budget', score: 0.4, current: true },
};

function render(note) {
  const rows = Object.entries({ name: note.name, description: note.description, ...note.metadata }).map(([key, value]) =>
    Array.isArray(value) ? key + ':\n- ' + value.join('\n- ') : key + ': ' + value);
  return '---\n' + rows.join('\n') + '\n---\n\n' + note.content + '\n';
}

function fixture(t, options = {}) {
  const dataDir = mkdtempSync(join(tmpdir(), 'steno-write-'));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));
  const config = { id: 'primary', dataDir, endpoint: 'http://127.0.0.1:19002', requestTimeoutMs: 2000, ...options };
  const control = join(dataDir, 'control');
  const root = config.legacy ? dataDir : join(dataDir, 'memory');
  mkdirSync(control);
  mkdirSync(root, { recursive: true });
  const calls = [];
  const client = new StenoClient(config, {
    async fetchImpl(url, init) {
      const job = new URL(url).pathname;
      const input = JSON.parse(init.body);
      calls.push({ job, input });
      const file = join(root, input.path);
      if (job === '/load') {
        return Response.json({ success: true, answer: readFileSync(file, 'utf8'), metadata: { path: input.path } });
      }
      assert.equal(job, '/write_create_only');
      mkdirSync(dirname(file), { recursive: true });
      writeFileSync(file, render(input), { flag: 'wx' });
      return Response.json({ success: true, answer: 'ok', metadata: { indexed: true } });
    },
  });
  return { config, root, control, client, calls };
}

test('compact notes are compatible with prior hashes; duplicate verified via load, never rewritten', async t => {
  const ctx = fixture(t);
  const first = await writeNote(compact, ctx);
  assert.deepEqual(first, {
    scope: ctx.config.id, path: 'digest/personal/codex-' + hash + '.md', name: 'codex-' + hash, sha256: hash,
    created: true, verified: true, acknowledged: true, indexed: true, index_skip_reason: null,
  });
  const again = await writeNote({ ...compact, summary: '合成摘要\n第二行' }, ctx);
  assert.deepEqual(again, { ...first, indexed: null, created: false });
  await assert.rejects(writeNote({ ...explicit, content: body }, ctx), /Duplicate/);
  assert.deepEqual(ctx.calls.map(c => c.job), ['/write_create_only', '/load', '/load']);
  assert.equal(ctx.calls[0].input.content, body);
  const [receipt] = readdirSync(ctx.control);
  assert.match(readFileSync(join(ctx.control, receipt), 'utf8'), /^[a-f0-9]{64}$/);
  unlinkSync(join(ctx.root, first.path));
  await assert.rejects(writeNote(compact, ctx), /unverified/);
  assert.equal(ctx.calls.length, 3, 'a stale receipt is not permission to restore a deleted note');
});

test('existing Codex 0.3.0 files are verified without adding another note', async t => {
  const ctx = fixture(t);
  const file = join(ctx.root, 'digest/personal/codex-' + hash + '.md');
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, '---\ndescription: 项目 / 甲\nname: codex-' + hash + '\n---\n\n' + body + '\n');
  await assert.rejects(writeNote({ ...explicit, content: body }, ctx), /Duplicate/);
  assert.equal((await writeNote(compact, ctx)).created, false);
  assert.deepEqual(ctx.calls.map(c => c.job), ['/load']);
});

test('explicit corrections verify associations, not just the body; no implicit replace', async t => {
  const ctx = fixture(t);
  const note = await writeNote(explicit, ctx);
  assert.deepEqual(ctx.calls[0].input, explicit);
  assert.equal((await writeNote(explicit, ctx)).created, false);
  const file = join(ctx.root, note.path);
  const original = readFileSync(file, 'utf8');
  for (const change of [
    { content: 'other' }, { name: 'different' }, { description: 'other' },
    { metadata: {} }, { metadata: { ...explicit.metadata, supersedes_ids: ['wrong'] } },
  ]) await assert.rejects(writeNote({ ...explicit, ...change }, ctx), /differs/);
  assert.equal(readFileSync(file, 'utf8'), original);
  writeFileSync(file, original.replace('plan-v1', 'wrong'));
  await assert.rejects(writeNote(explicit, ctx), /differs/);
  assert.equal(ctx.calls.filter(c => c.job === '/write_create_only').length, 1);
});

test('server-style quoted strings, wrapped scalars and arrays verify without a YAML runtime', async t => {
  const ctx = fixture(t, { legacy: true });
  const args = {
    ...explicit, name: 'Book 📚', description: "O'Connor: example long text",
    metadata: { five4_item: 'line\nnext', supersedes_ids: ['2026-12-26'], empty: [], separator: 'a\u2028b' },
  };
  mkdirSync(join(ctx.root, 'digest'));
  writeFileSync(join(ctx.root, args.path), [
    '---', "description: 'O''Connor: example", "  long text'", 'empty: []', "five4_item: 'line", '', "  next'",
    'name: "Book \\U0001F4DA"', 'supersedes_ids:', "- '2026-12-26'", "separator: 'a\u2028  b'", '---', '', explicit.content, '',
  ].join('\n'));
  assert.equal((await writeNote(args, ctx)).created, false);
  await assert.rejects(writeNote({ ...args, path: 'control/note.md' }, ctx), /Reserved/);
});

test('scan credentials before dispatch, including metadata keys, arrays, names and paths', async t => {
  const ctx = fixture(t);
  for (const value of [
    '密码：example', 'Bearer 01234567890', 'api_key=test', 'access_token : test',
    ...['RSA PRIVATE KEY', 'EC PRIVATE KEY'].map(label => `-----BEGIN ${label}-----`),
    'sk-0123456789', 'ghp_01234567890', 'github_pat_01234567890', 'https://example:password@invalid.test',
  ]) {
    assert.ok(containsCredential(value));
    await assert.rejects(writeNote({ ...compact, summary: value }, ctx), /credential/);
    await assert.rejects(writeNote({ ...explicit, metadata: { tags: [value] } }, ctx), /credential/);
  }
  for (const change of [{ metadata: { password: 'test' } }, { name: '令牌=test' }, { path: 'digest/密钥=test.md' }]) {
    await assert.rejects(writeNote({ ...explicit, ...change }, ctx), /credential/);
  }
  for (const title of ['a\nb', 'x'.repeat(121)]) await assert.rejects(writeNote({ ...compact, title }, ctx), /Invalid/);
  await assert.rejects(writeNote({ ...explicit, metadata: { value: '\0' } }, ctx), /Invalid/);
  assert.equal(ctx.calls.length, 0);
  assert.deepEqual(readdirSync(ctx.control), []);
});

test('reject traversal, redirected parents and hard-linked targets before dispatch', async t => {
  const ctx = fixture(t);
  for (const path of ['../escape.md', 'x.md:ads.md', 'digest/../other.md', 'note.yml']) {
    await assert.rejects(writeNote({ ...explicit, path }, ctx));
  }
  const outside = join(ctx.config.dataDir, 'other');
  mkdirSync(outside);
  symlinkSync(outside, join(ctx.root, 'digest'), process.platform === 'win32' ? 'junction' : 'dir');
  await assert.rejects(writeNote(explicit, ctx), /Redirected/);
  assert.deepEqual(readdirSync(outside), []);
  const old = join(outside, 'old.md');
  writeFileSync(old, render(explicit));
  linkSync(old, join(ctx.root, 'target.md'));
  await assert.rejects(writeNote({ ...explicit, path: 'target.md' }, ctx), /unsafe/);
  assert.equal(ctx.calls.length, 0);
});

test('receipt redirection and a changed authenticated readback cannot produce a success', async t => {
  const ctx = fixture(t);
  const first = await writeNote(compact, ctx);
  const [marker] = readdirSync(ctx.control);
  linkSync(join(ctx.control, marker), join(ctx.config.dataDir, 'duplicate'));
  await assert.rejects(writeNote(compact, ctx), /unsafe/);
  unlinkSync(join(ctx.config.dataDir, 'duplicate'));
  ctx.client.loadFile = async path => ({ ok: true, path, content: 'wrong' });
  await assert.rejects(writeNote(compact, ctx), /unverified/);
  assert.ok(existsSync(join(ctx.root, first.path)));
  assert.equal(ctx.calls.length, 2);
});

test('success without persistence, wrong metadata or a lost binding never yields a verified receipt', async t => {
  const ctx = fixture(t);
  ctx.client.writeFile = async () => ({ ok: true });
  await assert.rejects(writeNote(compact, ctx), /unverified/);
  ctx.client.writeFile = async path => {
    mkdirSync(dirname(join(ctx.root, path)), { recursive: true });
    writeFileSync(join(ctx.root, path), render({ ...explicit, metadata: {} }));
    return { ok: true };
  };
  await assert.rejects(writeNote(explicit, ctx), /unverified/);
  ctx.config.assertAvailable = () => { throw new Error('Binding expired'); };
  await assert.rejects(writeNote(explicit, ctx), /Binding expired/);
  assert.deepEqual(readdirSync(ctx.control), []);
});

test('independent processes serialize writes by both content and destination; locks released on failure', async t => {
  const ctx = fixture(t);
  const write = ctx.client.writeFile.bind(ctx.client);
  const moduleUrl = new URL('../write.mjs', import.meta.url).href;
  ctx.client.writeFile = async (...args) => {
    const probe = [
      "import {writeNote} from " + JSON.stringify(moduleUrl) + ";",
      "const input = JSON.parse(process.argv[1]);",
      "for (const args of input.attempts) {",
      "  try { await writeNote(args, {config: input.config}); process.exit(2); }",
      "  catch (error) { if (!/locked/.test(error.message)) throw error; }",
      "}",
    ].join('\n');
    const attempts = [{ ...explicit, path: 'other.md' }, { ...explicit, content: 'new body' }];
    const result = spawnSync(process.execPath, ['--input-type=module', '-e', probe, JSON.stringify({ attempts, config: ctx.config })],
      { windowsHide: true, timeout: 10000, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    return write(...args);
  };
  assert.equal((await writeNote(explicit, ctx)).created, true);
  assert.ok(readdirSync(ctx.control).every(name => name.endsWith('.ref')));
});
