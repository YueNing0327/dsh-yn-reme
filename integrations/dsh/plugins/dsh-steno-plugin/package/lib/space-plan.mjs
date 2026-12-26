import { randomBytes, randomUUID, createHash } from 'node:crypto';
import {
  closeSync, existsSync, fsyncSync, lstatSync, mkdirSync, openSync, readFileSync, realpathSync,
  renameSync, statSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { createServer } from 'node:net';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { normalizeEndpoint, resolveConfig, validEndpoint } from './config.mjs';
import { acquireLease } from './lease.mjs';

const fold = value => process.platform === 'win32' ? value.toLowerCase() : value;
const same = (a, b) => fold(a) === fold(b);
const secretDigest = token => createHash('sha256').update(token).digest('hex');

function inside(root, candidate) {
  const part = relative(root, candidate);
  return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep);
}

function absolute(value, homeDir) {
  if (typeof value !== 'string' || !value.trim()) throw new Error('Expected an absolute path');
  const input = value.trim().replace(/^~(?=[\\/]|$)/, () => homeDir);
  if (!isAbsolute(input) || input.split(/[\\/]/).includes('..')) throw new Error('Expected an absolute path: ' + input);
  return resolve(input);
}

// Validate existing ancestors even when the leaf is about to be created.
// Junctions/symlinks are not alternate names for a space (including dangling links).
function direct(file) {
  const parent = dirname(file);
  if (parent !== file) direct(parent);
  try {
    if (lstatSync(file).isSymbolicLink()) throw new Error('Redirected path: ' + file);
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  return file;
}

function realDirectory(directory) {
  const real = realpathSync.native(directory);
  if (!same(real, directory) || !statSync(real).isDirectory()) throw new Error('Redirected or invalid directory: ' + directory);
  return real;
}

function readToken(file) {
  direct(file);
  const stat = lstatSync(file);
  if (!stat.isFile() || stat.nlink !== 1) throw new Error('Invalid instance token file');
  const token = readFileSync(file, 'utf8').trim();
  if (!token || /[\r\n]/.test(token)) throw new Error('Empty or invalid instance token');
  return token;
}

export function verifyToken(space) {
  const token = readToken(space.tokenFile);
  if (secretDigest(token) !== space.tokenDigest) throw new Error('Instance token changed; reload space settings');
  return token;
}

export function verifyHotDirectory(space) {
  realDirectory(space.hotDir);
  for (const folder of [space.hotDir, direct(join(space.hotDir, 'pools'))]) {
    for (const name of ['rules.json', 'persona.json', 'public.json', 'release.json']) {
      const file = direct(join(folder, name));
      const info = lstatSync(file, { throwIfNoEntry: false });
      if (info && (!info.isFile() || info.nlink !== 1)) throw new Error('Invalid hot-layer link: ' + name);
    }
  }
}

function writeState(file, data) {
  const temp = file + '.' + randomUUID() + '.tmp';
  const fd = openSync(temp, 'wx', 0o600);
  try {
    try {
      writeFileSync(fd, JSON.stringify(data, null, 2) + '\n');
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    renameSync(temp, file);
  } finally {
    if (existsSync(temp)) unlinkSync(temp);
  }
}

async function allocateEndpoint(used) {
  for (;;) {
    const server = createServer();
    const port = await new Promise((accept, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', () => {
        const chosen = server.address().port;
        server.close(() => accept(String(chosen)));
      });
    });
    if (!used.has(port)) return 'http://127.0.0.1:' + port;
  }
}

function parseCron(value) {
  const fields = value.trim().split(/\s+/);
  if (fields.length !== 5) throw new Error('Expected a five-field dreamCron');
  fields.forEach((field, i) => {
    const [min, max] = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]][i];
    for (const part of field.split(',')) {
      const match = /^(\*|\d+)(?:-(\d+))?(?:\/([1-9]\d*))?$/.exec(part);
      if (!match || (match[1] === '*' && match[2]) ||
        (match[1] !== '*' && (+match[1] < min || +match[1] > max)) ||
        (match[2] && (+match[2] < +match[1] || +match[2] > max))) throw new Error('Invalid dreamCron: ' + value);
    }
  });
  return fields.join(' ');
}

export function parseSpaces(raw, env, runtime, previous = []) {
  const base = resolveConfig(raw, env, runtime);
  const { rootDir, homeDir } = runtime;
  const path = value => direct(absolute(value, homeDir));
  const inputs = raw.spaces === undefined ? [] : raw.spaces;
  if (!Array.isArray(inputs)) throw new Error('spaces must be an array');
  const rows = [...inputs];
  if (!rows.some(row => row?.id === 'default') && (!rows.length || rows.some(row => row?.managed !== false))) {
    rows.unshift({ id: 'default' });
  }
  const legacyEndpoint = normalizeEndpoint(raw.endpoint || env.STENO_ENDPOINT || '');
  const legacyStart = raw.autoStartBackend ?? (env.STENO_AUTO_START_BACKEND === undefined
    ? undefined : /^(1|yes|true)$/i.test(env.STENO_AUTO_START_BACKEND));
  const legacyLayout = existsSync(join(rootDir, 'daily')) || existsSync(join(rootDir, 'digest'));
  const hasLegacySettings = Boolean(legacyEndpoint || legacyStart !== undefined || legacyLayout ||
    base.authToken || base.tokenFile);
  const names = new Set(), ids = new Set(), ports = new Set(), dirs = new Set();
  const specs = rows.map(row => {
    const id = row?.id;
    if (typeof id !== 'string' || !/^[a-z][a-z0-9_-]{0,63}$/i.test(id) ||
        /^(con|prn|aux|nul|com\d|lpt\d)$/i.test(id) || ids.has(id.toLowerCase())) {
      throw new Error('Invalid or duplicate space ID: ' + id);
    }
    ids.add(id.toLowerCase());
    try {
      const primary = id === 'default';
      const name = row.name === undefined ? (primary ? '默认空间' : id) : row.name.trim();
      if (!name || /\p{Cc}/u.test(name) || names.has(name.toLowerCase())) throw new Error('Invalid or duplicate name: ' + name);
      names.add(name.toLowerCase());
      const inherit = primary ? raw : {};
      const option = (key, fallback) => row[key] ?? inherit[key] ?? fallback;
      const bool = (key, fallback) => {
        const value = option(key, fallback);
        if (typeof value !== 'boolean') throw new Error('Invalid ' + key);
        return value;
      };
      const integer = (key, fallback, low, high) => {
        const value = option(key, fallback);
        if (!Number.isInteger(value) || value < low || value > high) throw new Error('Invalid ' + key);
        return value;
      };
      const legacy = primary && !row.dataDir && !row.endpoint && hasLegacySettings;
      const managed = bool('managed', legacy ? (legacyStart ?? !(legacyEndpoint || base.authToken || base.tokenFile)) : true);
      const old = previous.find(entry => entry.id === id && entry.legacy === legacy && entry.managed === managed);
      const legacyWorkspace = legacy && managed;
      // An old server may expose all text below rootDir. Keep other libraries outside it.
      const implicitData = !hasLegacySettings
        ? join(rootDir, 'spaces', id) : join(rootDir + '-spaces', id);
      const dataDir = path(row.dataDir || old?.dataDir || (legacyWorkspace ? rootDir : implicitData));
      const tokenFile = row.tokenFile || (legacy && base.tokenFile) || (managed ? join(dataDir, 'control', 'instance-token') : '');
      if (!managed && !legacy && !tokenFile) throw new Error('External space requires tokenFile');
      const useOldHot = primary && (legacy || raw.hotDir || env.STENO_HOT_DIR);
      const hotDir = path(row.hotDir || (useOldHot && base.hotDir) || join(dataDir, 'hot'));
      if (tokenFile && (inside(join(dataDir, 'memory'), path(tokenFile)) || inside(hotDir, path(tokenFile)))) {
        throw new Error('Instance token cannot be inside memory or hot-layer directories');
      }
      const workspaceDirs = (row.workspaceDirs ?? []).map(value => {
        const directory = realDirectory(path(value));
        if (dirs.has(fold(directory))) throw new Error('Duplicate workspace binding: ' + directory);
        dirs.add(fold(directory));
        return directory;
      });
      const sharedReadSpaces = row.sharedReadSpaces ?? [];
      if (!Array.isArray(sharedReadSpaces) || sharedReadSpaces.some(other => other === id || !rows.some(r => r.id === other))) {
        throw new Error('Invalid sharedReadSpaces');
      }
      const endpoint = normalizeEndpoint(row.endpoint || (legacy && (legacyEndpoint || base.endpoint)) || (managed && old?.endpoint) || '');
      if (!endpoint && !managed) throw new Error('External space requires endpoint');
      if (endpoint) {
        if (!validEndpoint(endpoint)) throw new Error('Invalid endpoint');
        const url = new URL(endpoint);
        if ((managed || !legacy) && (!url.port || url.hostname !== '127.0.0.1' || url.protocol !== 'http:' || endpoint !== url.origin)) {
          throw new Error('Expected http://127.0.0.1:<port>');
        }
        const port = url.port || (url.protocol === 'https:' ? '443' : '80');
        if (ports.has(port)) throw new Error('Duplicate port: ' + port);
        ports.add(port);
      }
      return {
        ...base, id, name, managed, legacy, dataDir, workspaceDirs, endpoint,
        authToken: legacy && !managed && !row.tokenFile ? base.authToken : '',
        tokenFile: tokenFile ? path(tokenFile) : '', tokenHeader: legacy && !managed ? base.tokenHeader : 'X-ReMe-API-Token',
        hotDir, sharedHotDir: bool('sharedHotDir', false),
        sharedReadSpaces: [...sharedReadSpaces],
        evidenceDir: base.evidenceDir ? path(join(base.evidenceDir, id)) : '',
        autoMemoryEnabled: bool('autoMemoryEnabled', !legacy || managed),
        autoMemoryInterval: integer('autoMemoryInterval', 5, 1, 1000),
        autoMemoryRetryMs: integer('autoMemoryRetryMs', 1000, 1000, 60000),
        autoDreamEnabled: bool('autoDreamEnabled', false),
        dreamCron: parseCron(option('dreamCron', '0 23 * * *')),
      };
    } catch (error) {
      throw new Error('[' + id + '] ' + error.message);
    }
  });
  for (const a of specs) {
    for (const b of specs) {
      if (a === b) continue;
      if (inside(a.dataDir, b.dataDir) || (b.tokenFile && inside(a.dataDir, b.tokenFile)) ||
          (b.hotDir && inside(a.dataDir, b.hotDir)) || (a.tokenFile && same(a.tokenFile, b.tokenFile)) ||
          (a.hotDir && b.hotDir && same(a.hotDir, b.hotDir) && !(a.sharedHotDir && b.sharedHotDir))) {
        throw new Error('[' + a.id + ', ' + b.id + '] Conflicting data, token or hot-layer paths');
      }
    }
  }
  return { specs, ports };
}

function prepare(space) {
  const { dataDir, managed, hotDir, tokenFile } = space;
  const directories = managed || space.autoMemoryEnabled ? ['queue'] : [];
  if (managed) directories.push('control', ...(space.legacy ? ['daily', 'digest'] : ['memory/daily', 'memory/digest']));
  for (const directory of directories) {
    mkdirSync(direct(join(dataDir, directory)), { recursive: true, mode: 0o700 });
  }
  if (hotDir && (managed || space.legacy && space.initDefaultDirs && space.hotEnabled)) {
    mkdirSync(hotDir, { recursive: true, mode: 0o700 });
    for (const pool of ['rules', 'persona', 'public']) {
      const file = direct(join(hotDir, pool + '.json'));
      if (!existsSync(file) && !existsSync(join(hotDir, 'pools', pool + '.json'))) {
        writeFileSync(file, '[]\n', { flag: 'wx', mode: 0o600 });
      }
    }
  }
  if (managed && !existsSync(tokenFile)) {
    mkdirSync(dirname(tokenFile), { recursive: true, mode: 0o700 });
    writeFileSync(tokenFile, randomBytes(32).toString('hex') + '\n', { flag: 'wx', mode: 0o600 });
  }
  if (tokenFile) {
    const token = readToken(tokenFile);
    if (managed && token.length < 32) throw new Error('Managed token must have at least 32 characters');
    space.tokenDigest = secretDigest(token);
  }
}

export async function planSpaces(raw, env, runtime) {
  const file = direct(join(runtime.rootDir, 'control', 'spaces.json'));
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const owner = acquireLease(file + '.lock');
  try {
    const state = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : { version: 1, spaces: [] };
    if (state.version !== 1 || !Array.isArray(state.spaces)) throw new Error('Invalid space state');
    const { specs, ports } = parseSpaces(raw, env, runtime, state.spaces);
    const secrets = new Set();
    for (const space of specs) {
      if (!space.endpoint) {
        space.endpoint = await allocateEndpoint(ports);
        ports.add(new URL(space.endpoint).port);
      }
      try {
        prepare(space);
      } catch (error) {
        space.fault = error.message;
      }
      if (space.tokenDigest) {
        if (secrets.has(space.tokenDigest)) throw new Error('[' + space.id + '] Duplicate space credentials');
        secrets.add(space.tokenDigest);
      }
    }
    // Keep retired assignments for re-adding a space. Settings, not this file, grant access.
    const rows = specs.map(({ id, name, legacy, managed, endpoint, dataDir, workspaceDirs }) =>
      ({ id, name, legacy, managed, endpoint, dataDir, workspaceDirs }));
    const retired = state.spaces.filter(old => !rows.some(row => row.id === old.id));
    owner();
    writeState(file, { version: 1, active: rows.map(row => row.id), spaces: [...rows, ...retired] });
    return specs;
  } finally {
    unlinkSync(owner());
  }
}

export function matchSession(spaces, session, store) {
  if (!session?.id || !store?.get || store.get(session.id) !== session || !session.header ||
    (session.header.id !== undefined && session.header.id !== session.id)) throw new Error('Unregistered Steno session');
  const { cwd, origin, delegationDepth } = session.header;
  if ((origin === 'subagent' || delegationDepth > 0) && spaces[0].rootAgentsOnly) throw new Error('rootAgentsOnly is enabled');
  const fallback = spaces.find(space => space.id === 'default');
  if (!cwd && spaces.length === 1 && fallback && !fallback.workspaceDirs.length) return fallback;
  if (!cwd || !isAbsolute(cwd) || cwd.split(/[\\/]/).includes('..')) throw new Error('Missing trusted workspace directory');
  const path = resolve(cwd);
  const matches = spaces.flatMap(space => space.workspaceDirs.filter(root => inside(root, path)).map(root => ({ root, space })));
  matches.sort((a, b) => b.root.length - a.root.length);
  const selected = matches[0]?.space || fallback;
  if (!selected) throw new Error('Unbound Steno workspace');
  try {
    realDirectory(direct(path));
  } catch (error) {
    throw new Error('[' + selected.id + '] ' + error.message);
  }
  return selected;
}
