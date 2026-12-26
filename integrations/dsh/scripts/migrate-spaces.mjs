#!/usr/bin/env node
// Offline migration of a dedicated Steno options JSON, not an editor for a DSH profile.
// No router execution, service calls, backend lifecycle or deletion of memory data.
import { createHash, randomUUID } from 'node:crypto';
import {
  constants, copyFileSync, createReadStream, lstatSync, mkdirSync,
  readFileSync, readdirSync, realpathSync, renameSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { createServer } from 'node:net';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { once } from 'node:events';
import { parseSpaces } from '../plugins/dsh-steno-plugin/package/lib/space-plan.mjs';

const sha = value => createHash('sha256').update(value).digest('hex');
const json = value => JSON.stringify(value, null, 2) + '\n';
const stat = file => lstatSync(file, { throwIfNoEntry: false });
const fail = message => { throw new Error(message); };
const inside = (parent, file) => {
  const rel = relative(parent, file);
  return rel !== '..' && !rel.startsWith('..' + sep) && !isAbsolute(rel);
};
const key = value => process.platform === 'win32' ? value.toLowerCase() : value;

function checked(file, kind = 'file') {
  if (typeof file !== 'string' || !isAbsolute(file)) fail('Expected an absolute path');
  const info = stat(file);
  if (!(kind === 'dir' ? info?.isDirectory() : info?.isFile()) ||
      relative(resolve(file), realpathSync.native(file)) !== '') {
    fail('Missing or redirected ' + kind);
  }
  return realpathSync.native(file);
}

function target(file) {
  const result = resolve(file);
  checked(dirname(result), 'dir');
  if (stat(result)) checked(result);
  return result;
}

function decode(file) {
  try {
    return JSON.parse(readFileSync(checked(file), 'utf8').replace(/^\uFEFF/, ''));
  } catch {
    fail('Invalid JSON input');
  }
}

function exclusive(file, bytes) {
  writeFileSync(file, bytes, { mode: 0o600, flag: 'wx' });
}

function digest(file) {
  return stat(file) ? sha(readFileSync(checked(file))) : null;
}

function replace(file, expected, bytes) {
  if (digest(file) !== expected) fail('Configuration changed; refusing to overwrite it');
  if (bytes === null) return unlinkSync(file);
  const temp = file + '.' + randomUUID() + '.tmp';
  exclusive(temp, bytes);
  try {
    if (digest(file) !== expected) fail('Configuration changed during migration');
    renameSync(temp, file);
  } finally {
    if (stat(temp)) unlinkSync(temp);
  }
}

// Include empty directories as well as every byte of each file; do not emit filenames.
async function inventory(root, clone) {
  const entries = {};
  async function walk(dir) {
    for (const name of readdirSync(dir).sort()) {
      const file = join(dir, name);
      const rel = relative(root, file);
      const pathHash = sha(rel.split(sep).join('/'));
      const dest = clone && join(clone, rel);
      if (stat(file)?.isDirectory()) {
        checked(file, 'dir');
        entries[pathHash] = 'directory';
        if (dest) mkdirSync(dest, { mode: 0o700 });
        await walk(file);
      } else {
        checked(file);
        const hash = createHash('sha256');
        for await (const chunk of createReadStream(file)) hash.update(chunk);
        entries[pathHash] = hash.digest('hex');
        if (dest) copyFileSync(file, dest, constants.COPYFILE_EXCL);
      }
    }
  }
  await walk(checked(root, 'dir'));
  return entries;
}

function changes(before, after) {
  const added = Object.keys(after).filter(k => !(k in before)).length;
  const removed = Object.keys(before).filter(k => !(k in after)).length;
  const changed = Object.keys(before).filter(k => k in after && before[k] !== after[k]).length;
  return { added, removed, changed, identical: !added && !removed && !changed };
}

function validatedSpaces(plan, rootDir) {
  if (!Array.isArray(plan?.spaces) || !plan.spaces.length) fail('Expected a non-empty spaces array');
  const tokens = new Set();
  const spaces = plan.spaces.map(item => {
    const { id, name, endpoint, workspaceDirs, managed } = item;
    if (typeof name !== 'string' || managed !== false || typeof endpoint !== 'string') {
      fail('Expected a name, endpoint and managed:false');
    }
    if (!Array.isArray(workspaceDirs) || !workspaceDirs.length) fail('Workspace binding required');
    const dirs = workspaceDirs.map(value => checked(value, 'dir'));
    const dataDir = checked(item.dataDir, 'dir');
    checked(join(dataDir, 'memory'), 'dir');
    const hotDir = checked(item.hotDir ?? join(dataDir, 'hot'), 'dir');
    const tokenFile = checked(item.tokenFile ?? join(dataDir, 'control', 'instance-token'));
    if (!inside(dataDir, hotDir) || !inside(dataDir, tokenFile) ||
        inside(join(dataDir, 'memory'), tokenFile) || inside(hotDir, tokenFile) || stat(tokenFile).nlink !== 1) {
      fail('Use distinct local hot and control paths within the space data root');
    }
    const token = readFileSync(tokenFile, 'utf8').trim();
    if (token.length < 32 || /\s/.test(token)) fail('Invalid instance token');
    if (tokens.has(sha(token))) fail('Duplicate instance token');
    tokens.add(sha(token));
    const { autoMemoryEnabled = false, autoMemoryInterval = 1, autoDreamEnabled = false,
      autoMemoryRetryMs, dreamCron = '0 23 * * *', sharedReadSpaces = [] } = item;
    if (!Array.isArray(sharedReadSpaces) || sharedReadSpaces.length) fail('Disable read sharing before migration');
    return { id, name: name.trim(), workspaceDirs: dirs, endpoint, managed, dataDir, hotDir, tokenFile,
      autoMemoryEnabled, autoMemoryInterval, autoMemoryRetryMs, autoDreamEnabled, dreamCron, sharedReadSpaces };
  });
  try {
    // Reuse the exact plugin validation; never call planSpaces (it would create state).
    parseSpaces({ spaces }, {}, { rootDir, baseDir: rootDir, homeDir: rootDir });
  } catch {
    fail('Invalid or conflicting space settings');
  }
  return spaces;
}

// Reserve different OS-assigned ports while planning. Never contact or reuse a source endpoint.
async function remap(spaces, cloneRoot) {
  const servers = [];
  const ports = new Set(spaces.map(item => Number(new URL(item.endpoint).port) || 80));
  try {
    for (const space of spaces) {
      let port;
      do {
        const server = createServer();
        servers.push(server);
        server.listen(0, '127.0.0.1');
        await once(server, 'listening');
        port = server.address().port;
      } while (ports.has(port));
      ports.add(port);
      const dataDir = join(cloneRoot, space.id);
      space.endpoint = 'http://127.0.0.1:' + port;
      for (const field of ['tokenFile', 'hotDir']) {
        space[field] = join(dataDir, relative(space.dataDir, space[field]));
      }
      space.dataDir = dataDir;
    }
  } finally {
    for (const server of servers) server.close();
  }
}

async function migrate(mode, input, output, receiptPath, clonePath) {
  if (mode === 'clone' && !clonePath?.trim()) fail('Expected a new clone directory');
  const planPath = checked(resolve(input));
  const spaces = validatedSpaces(decode(planPath), dirname(planPath));
  const config = target(output), receipt = target(receiptPath), backup = target(receipt + '.before');
  const cloneRoot = clonePath && target(clonePath);
  const files = [planPath, config, receipt, backup];
  if (!config.endsWith('.json') || !receipt.endsWith('.json') ||
      new Set(files.map(key)).size !== files.length || stat(receipt) || stat(backup) ||
      (cloneRoot && (stat(cloneRoot) || files.some(file => inside(cloneRoot, file)))) ||
      spaces.some(({ dataDir }) => files.some(file => inside(dataDir, file)) ||
        (cloneRoot && inside(dataDir, cloneRoot)))) fail('Unsafe or occupied output; use separate new paths');
  const before = stat(config) ? readFileSync(config) : null;
  if (before) {
    const old = decode(config);
    if (!old || typeof old !== 'object' || Array.isArray(old)) fail('Expected a dedicated Steno options JSON');
  }
  if (cloneRoot) mkdirSync(cloneRoot, { mode: 0o700 });
  const sources = [];
  for (const { id, dataDir } of spaces) {
    const copy = cloneRoot && join(cloneRoot, id);
    if (copy) mkdirSync(copy, { mode: 0o700 });
    const entries = await inventory(dataDir, copy);
    if (copy && !changes(entries, await inventory(copy)).identical) fail('Clone verification failed');
    sources.push({ id, dataDir, entries });
  }
  for (const { dataDir, entries } of sources) {
    if (!changes(entries, await inventory(dataDir)).identical) fail('Source changed; retry from a quiet snapshot');
  }
  if (cloneRoot) await remap(spaces, cloneRoot);
  const installed = json({ spaces });
  const originalHash = before === null ? null : sha(before);
  if (before !== null) exclusive(backup, before);
  exclusive(receipt, json({ format: 'steno-migration/1', mode, config, originalHash,
    installedHash: sha(installed), cloneRoot, sources }));
  replace(config, originalHash, installed);
  return { mode, sourceVerified: true, cloneVerified: Boolean(cloneRoot),
    spaces: sources.map(({ id, entries }) => ({ id,
      files: Object.values(entries).filter(value => value !== 'directory').length })) };
}

async function rollback(receiptPath) {
  const receipt = checked(resolve(receiptPath));
  const plan = decode(receipt);
  if (plan?.format !== 'steno-migration/1' || !Array.isArray(plan.sources) || !plan.sources.length ||
      !['apply', 'clone'].includes(plan.mode) || (plan.mode === 'clone' && !isAbsolute(plan.cloneRoot)) ||
      !isAbsolute(plan.config) || !plan.config.endsWith('.json') ||
      plan.sources.some(({ dataDir }) => !isAbsolute(dataDir) || inside(dataDir, plan.config)) ||
      (plan.cloneRoot && inside(plan.cloneRoot, plan.config))) fail('Invalid migration receipt');
  const config = target(plan.config);
  const current = digest(config);
  if (current !== plan.originalHash) {
    if (!current || current !== plan.installedHash) fail('Configuration changed; refusing to overwrite it');
    const installed = decode(config);
    if (!Array.isArray(installed?.spaces) || installed.spaces.length !== plan.sources.length ||
        installed.spaces.some((space, index) => {
          const { id, dataDir } = plan.sources[index];
          return space.id !== id || space.managed !== false ||
            space.dataDir !== (plan.cloneRoot ? join(plan.cloneRoot, id) : dataDir);
        })) fail('Receipt does not describe the installed spaces');
    const before = plan.originalHash === null ? null : readFileSync(checked(receipt + '.before'));
    if (before !== null && sha(before) !== plan.originalHash) fail('Original backup has changed');
    replace(config, current, before);
  }
  if (digest(config) !== plan.originalHash) fail('Configuration restoration failed');
  const spaces = [];
  for (const { id, dataDir, entries } of plan.sources) {
    spaces.push({ id, ...changes(entries, await inventory(dataDir)) });
  }
  return { mode: 'rollback', configRestored: true, sourceVerified: spaces.every(s => s.identical), spaces };
}

try {
  const [mode, ...args] = process.argv.slice(2);
  let result;
  if (mode === 'rollback' && args.length === 1) result = await rollback(...args);
  else if ((mode === 'apply' && args.length === 3) || (mode === 'clone' && args.length === 4)) {
    result = await migrate(mode, ...args);
  } else fail('Usage: apply PLAN CONFIG RECEIPT | clone PLAN CONFIG RECEIPT NEW_DIR | rollback RECEIPT');
  console.log(JSON.stringify(result));
  if (!result.sourceVerified) process.exitCode = 2;
} catch (error) {
  // Do not print arbitrary file names, JSON fragments or token bytes.
  console.error('Steno migration failed:', error.code || error.message);
  process.exitCode = 1;
}
