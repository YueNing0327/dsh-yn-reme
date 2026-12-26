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
export function direct(file) {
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

export function normalizeWorkspaceDir(value, homeDir) {
  return realDirectory(direct(absolute(value, homeDir)));
}

export function workspaceKey(directory) {
  return fold(resolve(directory));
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

export function writeState(file, data) {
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

// Bind, never contact an unknown listener. The authenticated worker still
// needs to acquire its own socket before the first request is allowed.
function probePort(port) {
  return new Promise((accept, reject) => {
    const server = createServer();
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => {
      const chosen = server.address().port;
      server.close(() => accept(String(chosen)));
    });
  });
}

async function allocateEndpoint(used) {
  for (;;) {
    const port = await probePort(0);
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

// Only these messages can cross the settings RPC boundary. The full filesystem
// error and endpoint details belong in the host-side diagnostic, not the UI.
const errors = {
  INVALID_WORKSPACE: ['workspaceDirs', '请选择存在且未重定向的工作区绝对目录。'],
  DUPLICATE_WORKSPACE: ['workspaceDirs', '该目录已绑定记忆库。'],
  INVALID_SPACE: ['spaces', '记忆库配置无效，请检查配置后重试。'],
  DUPLICATE_PORT: ['endpoint', '该记忆库的服务地址已被占用。'],
  DUPLICATE_CREDENTIALS: ['tokenFile', '记忆库不能共用访问凭据。'],
  CONFLICTING_PATHS: ['dataDir', '记忆库的数据、访问凭据或热层路径冲突。'],
};

function problem(code, detail) {
  const [field, message] = errors[code];
  return Object.assign(new Error(detail), { validationError: { code, field, message } });
}

function markInvalid(space, error) {
  space.invalidConfig = true;
  space.fault = error.message;
  space.validationError = error.validationError || problem('INVALID_SPACE').validationError;
  return space;
}

function validId(id) {
  return typeof id === 'string' && /^[a-z][a-z0-9_-]{0,63}$/i.test(id)
    && !/^(con|prn|aux|nul|com\d|lpt\d)$/i.test(id);
}

function overlaps(a, b) {
  return inside(a.dataDir, b.dataDir) || (b.tokenFile && inside(a.dataDir, b.tokenFile)) ||
    (b.hotDir && inside(a.dataDir, b.hotDir)) || (a.tokenFile && same(a.tokenFile, b.tokenFile)) ||
    (a.hotDir && b.hotDir && inside(a.hotDir, b.hotDir) &&
      !(same(a.hotDir, b.hotDir) && a.sharedHotDir && b.sharedHotDir));
}

function portOf(endpoint) {
  const url = new URL(endpoint);
  return url.port || (url.protocol === 'https:' ? '443' : '80');
}

function checkCredential(space) {
  if (!space.tokenFile) return;
  const token = readToken(space.tokenFile);
  if (space.managed && token.length < 32) throw new Error('Managed token must have at least 32 characters');
  space.tokenDigest = secretDigest(token);
}

function credential(space) {
  return space.tokenDigest || (space.authToken && secretDigest(space.authToken));
}

// Never let a row reserve *some* of its resources before failing a later
// check: that can turn a single invalid binding into a cascade of failures.
function claim(space, accepted, ports) {
  const roots = new Set(space.workspaceDirs.map(workspaceKey));
  if (roots.size !== space.workspaceDirs.length) throw problem('DUPLICATE_WORKSPACE', 'Duplicate workspace binding');
  const port = space.endpoint && portOf(space.endpoint);
  if (port && ports.has(port)) throw problem('DUPLICATE_PORT', 'Duplicate port: ' + port);
  for (const other of accepted) {
    if (space.id.toLowerCase() === other.id.toLowerCase()) throw new Error('Duplicate space ID');
    if (space.name.toLowerCase() === other.name.toLowerCase()) throw new Error('Duplicate space name');
    if (other.workspaceDirs.some(directory => roots.has(workspaceKey(directory)))) {
      throw problem('DUPLICATE_WORKSPACE', 'Duplicate workspace binding');
    }
    if (overlaps(space, other) || overlaps(other, space)) {
      throw problem('CONFLICTING_PATHS', 'Conflicting data, token or hot-layer paths');
    }
    if (credential(space) && credential(space) === credential(other)) {
      throw problem('DUPLICATE_CREDENTIALS', 'Duplicate space credentials');
    }
  }
  if (port) ports.add(port);
  accepted.push(space);
}

// The migration CLI deliberately keeps all-or-nothing validation. Runtime
// planning instead turns rejected rows into non-routable directory claims.
export function parseSpaces(raw, env, runtime, previous = []) {
  return parseRows(raw, env, runtime, { spaces: previous }, false);
}

function parseRows(raw, env, runtime, state, isolate) {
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
  const prior = new Map(state.spaces.map(entry => [entry.id, entry]));
  function parseRow(row) {
    const id = row?.id;
    if (!validId(id) || Array.isArray(row) || typeof row !== 'object') throw new Error('Invalid space ID');
    // Volatile rows arrive without coercion. Only omission means "default";
    // null, false, zero and arrays are not aliases for an absent path.
    for (const field of ['name', 'endpoint', 'tokenFile', 'dataDir', 'hotDir', 'dreamCron']) {
      if (row[field] !== undefined && typeof row[field] !== 'string') throw new Error('Invalid ' + field);
    }
    const primary = id === 'default';
    const name = row.name === undefined ? (primary ? '默认空间' : id) : row.name.trim();
    if (!name || /\p{Cc}/u.test(name)) throw new Error('Invalid name');
    const inherit = primary ? raw : {};
    const option = (key, fallback) => row[key] === undefined ? (inherit[key] ?? fallback) : row[key];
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
    const saved = prior.get(id);
    const old = saved && saved.legacy === legacy && saved.managed === managed ? saved : undefined;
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
    let workspaceDirs;
    try {
      const directories = row.workspaceDirs === undefined ? [] : row.workspaceDirs;
      if (!Array.isArray(directories)) throw new Error('workspaceDirs must be an array');
      workspaceDirs = Array.from(directories, value => normalizeWorkspaceDir(value, homeDir));
    } catch (error) {
      throw problem('INVALID_WORKSPACE', error.message);
    }
    const sharedReadSpaces = row.sharedReadSpaces === undefined ? [] : row.sharedReadSpaces;
    if (!Array.isArray(sharedReadSpaces) || [...sharedReadSpaces].some(other => !validId(other) ||
        other === id || !rows.some(r => r?.id === other))) {
      throw new Error('Invalid sharedReadSpaces');
    }
    const endpoint = normalizeEndpoint(row.endpoint || (legacy && (legacyEndpoint || base.endpoint)) || (managed && old?.endpoint) || '');
    if (!endpoint && !managed) throw new Error('External space requires endpoint');
    if (endpoint) {
      if (!validEndpoint(endpoint)) throw new Error('Invalid endpoint');
      const url = new URL(endpoint);
      if ((managed || !legacy) && (!Number(url.port) || url.hostname !== '127.0.0.1' || url.protocol !== 'http:' || endpoint !== url.origin)) {
        throw new Error('Expected http://127.0.0.1:<port>');
      }
    }
    const space = {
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
    if (isolate && (!managed || existsSync(space.tokenFile))) checkCredential(space);
    return space;
  }
  return validateRows({ rows, parseRow, base, prior, state, isolate, runtime });
}

function sameAssignment(space, previous) {
  return previous && previous.managed === space.managed && previous.legacy === space.legacy &&
    previous.dataDir === space.dataDir && previous.endpoint === space.endpoint &&
    JSON.stringify(previous.workspaceDirs) === JSON.stringify(space.workspaceDirs);
}

function unchanged(space, live) {
  return live && !live.fault && sameAssignment(space, live) &&
    ['tokenFile', 'tokenDigest', 'authToken', 'hotDir', 'sharedHotDir', 'sharedReadSpaces'].every(
      key => JSON.stringify(live[key]) === JSON.stringify(space[key]));
}

// A rejected directory may not exist yet. Keep a lexical claim even then,
// so creating it later cannot cause a request to fall through to default.
function blockedDirectories(values, homeDir) {
  const result = [];
  for (const value of Array.isArray(values) ? values : [values]) {
    if (typeof value !== 'string') continue;
    const path = value.trim().replace(/^~(?=[\\/]|$)/, () => homeDir);
    if (isAbsolute(path)) result.push(resolve(path));
  }
  return result;
}

function validateRows({ rows, parseRow, base, prior, state, isolate, runtime }) {
  const candidates = [], failures = [], specs = [], ports = new Set();
  const active = runtime.runningSpaces;
  function reject(row, error) {
    if (!isolate) throw new Error('[' + (validId(row?.id) ? row.id : '?') + '] ' + error.message);
    failures.push({ row, error });
  }

  for (const row of rows) {
    let space;
    try {
      space = parseRow(row);
    } catch (error) {
      reject(row, error);
      // A typo submitted in place of an actively served binding must not
      // evict the healthy library. Never restore access from history alone.
      const live = active?.get(row?.id);
      if (error.validationError?.code !== 'INVALID_WORKSPACE' || !live?.workspaceDirs.length ||
          !Array.isArray(row.workspaceDirs) || !row.workspaceDirs.every(path => typeof path === 'string')) continue;
      try {
        space = parseRow({ ...row, workspaceDirs: live.workspaceDirs });
        if (!unchanged(space, live)) continue;
      } catch { continue; }
    }
    const live = active?.get(space.id);
    const previous = prior.get(space.id);
    const incumbent = previous?.name === space.name &&
      (live ? unchanged(space, live) : sameAssignment(space, previous));
    const priority = incumbent ? 0 : space.id === 'default' ? 1 : previous ? 2 : 3;
    candidates.push({ row, space, priority });
  }
  const ordered = isolate ? [...candidates].sort((a, b) => a.priority - b.priority) : candidates;
  for (const { row, space } of ordered) {
    try {
      claim(space, specs, ports);
    } catch (error) {
      reject(row, error);
    }
  }
  // Resource precedence must not reorder the user's healthy rows.
  const order = new Map(candidates.map(({ space }, index) => [space, index]));
  specs.sort((a, b) => order.get(a) - order.get(b));

  // Place valid owners first so a duplicate row cannot shadow one of them.
  // Invalid rows do not receive a usable client configuration or grants.
  const used = new Set(specs.map(space => space.id.toLowerCase()));
  const configured = new Set(rows.map(row => row?.id).filter(validId).map(id => id.toLowerCase()));
  const blockedOwners = new Set();
  let sequence = 0;
  for (const { row, error } of failures) {
    const requestedId = validId(row?.id) ? row.id : null;
    let id = requestedId;
    const directories = blockedDirectories(row?.workspaceDirs, runtime.homeDir);
    if (id && !used.has(id.toLowerCase())) {
      directories.push(...blockedDirectories(prior.get(id)?.workspaceDirs, runtime.homeDir));
      if (prior.has(id)) blockedOwners.add(id);
    } else {
      do { id = 'invalid-' + (++sequence); } while (configured.has(id));
      // An anonymous/duplicate row can replace an entire active row. Retain
      // only denial claims across restart, never grants based on history.
      for (const oldId of [...state.active, ...state.blockedOwners]) {
        if (!configured.has(oldId.toLowerCase()) && prior.has(oldId)) {
          blockedOwners.add(oldId);
          directories.push(...blockedDirectories(prior.get(oldId).workspaceDirs, runtime.homeDir));
        }
      }
    }
    used.add(id.toLowerCase());
    const name = typeof row?.name === 'string' && row.name.trim() ? row.name.trim() : '无效记忆库';
    specs.push(markInvalid({
      ...base, id, name, requestedId, workspaceDirs: [...new Set(directories)], sharedReadSpaces: [],
      managed: false, tokenFile: '', endpoint: '', authToken: '', hotDir: '', hotEnabled: false,
      autoMemoryEnabled: row?.autoMemoryEnabled === true, autoDreamEnabled: row?.autoDreamEnabled === true,
    }, error));
  }
  return blockedOwners.size ? { specs, ports, blockedOwners: [...blockedOwners] } : { specs, ports };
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
  checkCredential(space);
}

function readState(file) {
  if (!existsSync(file)) return { spaces: [], active: [], blockedOwners: [] };
  const state = JSON.parse(readFileSync(file, 'utf8'));
  if (state?.version !== 1 || !Array.isArray(state.spaces)) throw new Error('Invalid space state');
  const ids = values => Array.isArray(values) ? values.filter(validId) : [];
  return {
    spaces: state.spaces.filter(row => validId(row?.id)),
    active: ids(state.active), blockedOwners: ids(state.blockedOwners),
  };
}

/** The same validation as loading, without creating files or opening sockets. */
export function previewSpaces(raw, env, runtime) {
  const file = direct(join(runtime.rootDir, 'control', 'spaces.json'));
  return parseRows(raw, env, runtime, readState(file), true).specs;
}

function ownsEndpoint(space, live) {
  if (!live?.backend || live.endpoint !== space.endpoint) return false;
  try {
    live.backend.assertRunning();
    return true;
  } catch { return false; }
}

export async function planSpaces(raw, env, runtime) {
  const file = direct(join(runtime.rootDir, 'control', 'spaces.json'));
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const owner = acquireLease(file + '.lock');
  try {
    const previous = readState(file);
    const { specs, ports, blockedOwners } = parseRows(raw, env, runtime, previous, true);
    const secrets = new Set();
    for (const space of specs) {
      if (space.invalidConfig) continue;
      try {
        if (!space.endpoint) {
          space.endpoint = await allocateEndpoint(ports);
          ports.add(portOf(space.endpoint));
        } else if (space.managed && !ownsEndpoint(space, runtime.runningSpaces?.get(space.id))) {
          // A saved endpoint participates in the durable queue identity.
          // An occupied port is a local fault, not permission to relocate.
          try { await probePort(Number(portOf(space.endpoint))); }
          catch { throw problem('DUPLICATE_PORT', 'Managed port is unavailable'); }
        }
        prepare(space);
        const key = credential(space);
        if (key && secrets.has(key)) throw problem('DUPLICATE_CREDENTIALS', 'Duplicate space credentials');
        if (key) secrets.add(key);
      } catch (error) {
        markInvalid(space, error);
      }
    }
    // Keep retired assignments for re-adding a space. Settings, not this file, grant access.
    const rows = specs.filter(space => !space.invalidConfig).map(({ id, name, legacy, managed, endpoint, dataDir, workspaceDirs }) =>
      ({ id, name, legacy, managed, endpoint, dataDir, workspaceDirs }));
    const retired = previous.spaces.filter(old => !rows.some(row => row.id === old.id));
    owner();
    writeState(file, { version: 1, active: rows.map(row => row.id), blockedOwners, spaces: [...rows, ...retired] });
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
  return selectWorkspace(spaces, cwd, fallback);
}

export function selectWorkspace(spaces, cwd, fallback) {
  if (!cwd || !isAbsolute(cwd) || cwd.split(/[\\/]/).includes('..')) throw new Error('Missing trusted workspace directory');
  const path = resolve(cwd);
  const matches = spaces.flatMap(space => space.workspaceDirs.filter(root => inside(root, path)).map(root => ({ root, space })));
  matches.sort((a, b) => b.root.length - a.root.length ||
    Number(Boolean(a.space.invalidConfig)) - Number(Boolean(b.space.invalidConfig)));
  const selected = matches[0]?.space || fallback;
  if (!selected) throw new Error('Unbound Steno workspace');
  try {
    realDirectory(direct(path));
  } catch (error) {
    throw new Error('[' + selected.id + '] ' + error.message);
  }
  return selected;
}

// Stdio clients consume only operator-authorized attachments. Never use the
// planner's cache of retired assignments or take a lifecycle/queue lease.
export function inspectExternalSpaces(document, runtime) {
  if (!Array.isArray(document?.spaces) || !document.spaces.length) throw new Error('Missing Steno spaces');
  for (const row of document.spaces) {
    if (row?.managed !== false || !Array.isArray(row.workspaceDirs) ||
        row.workspaceDirs.some(dir => typeof dir !== 'string' || !isAbsolute(dir)) ||
        !row.dataDir || !row.endpoint || !row.tokenFile) throw new Error('Incomplete external Steno binding');
  }
  const state = { spaces: [], active: [], blockedOwners: [] };
  return parseRows(document, {}, runtime, state, true).specs;
}
