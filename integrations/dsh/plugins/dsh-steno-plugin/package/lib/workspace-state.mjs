import { createHash, randomUUID } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, unlinkSync } from 'node:fs';
import { basename, isAbsolute, join, resolve } from 'node:path';
import { acquireLease } from './lease.mjs';
import { direct, workspaceKey, writeState } from './space-plan.mjs';

const hash = value => createHash('sha256').update(value).digest('hex');
export const directoryKey = directory => 'ws-' + hash(workspaceKey(resolve(directory))).slice(0, 32);

function readPrivate(file) {
  const stat = lstatSync(direct(file));
  if (!stat.isFile() || stat.nlink !== 1) throw new Error('Invalid Steno control file');
  return JSON.parse(readFileSync(file, 'utf8'));
}

export function loadPreferences(rootDir) {
  const file = direct(join(rootDir, 'control', 'workspaces.json'));
  if (!existsSync(file)) return { version: 1, revision: null, bindings: [], autoMemory: {} };
  const data = readPrivate(file);
  if (data?.version !== 1 || typeof data.revision !== 'string' || !Array.isArray(data.bindings) ||
      !data.autoMemory || typeof data.autoMemory !== 'object' || Array.isArray(data.autoMemory)) {
    throw new Error('Invalid Steno workspace preferences');
  }
  return data;
}

// The RPC changes only these two preferences. In particular this file cannot
// select credentials, an endpoint, an existing data directory or a read grant.
export function savePreferences(rootDir, preferences) {
  const file = direct(join(rootDir, 'control', 'workspaces.json'));
  const owner = acquireLease(file + '.lock');
  try {
    if (loadPreferences(rootDir).revision !== preferences.revision) throw new Error('Stale workspace preferences');
    preferences.revision = randomUUID();
    writeState(file, preferences);
  } finally {
    unlinkSync(owner());
  }
}

export function composeSpaces(raw, preferences, homeDir) {
  if (raw.spaces !== undefined && !Array.isArray(raw.spaces)) throw new Error('spaces must be an array');
  const spaces = structuredClone(raw.spaces ?? []);
  const generated = new Set();
  for (const record of preferences.bindings) {
    if (record?.generated === false) continue; // manual rows still require explicit host configuration
    const path = record?.directory;
    if (typeof path !== 'string' || record.id !== directoryKey(path) || typeof record.enabled !== 'boolean') {
      spaces.push({ id: record?.id, workspaceDirs: path ? [path] : [], managed: 'invalid' });
      continue;
    }
    generated.add(record.id);
    // Do not let two identical display names make different workspaces collide.
    // The UI name comes from the host, not this machine-generated plan.
    spaces.push({ id: record.id, workspaceDirs: [path] });
  }
  const primary = spaces.find(row => row?.id === 'default');
  if (generated.size && Array.isArray(primary?.workspaceDirs)) {
    primary.workspaceDirs = primary.workspaceDirs.filter(path => {
      if (typeof path !== 'string') return true;
      // Splitting a default root into its own library must still shield the
      // default if the directory is later removed or disconnected.
      const expanded = path.trim().replace(/^~(?=[\\/]|$)/, () => homeDir);
      return !isAbsolute(expanded) || !generated.has(directoryKey(expanded));
    });
  }
  return { ...raw, spaces };
}

export function preferenceFor(preferences, directory, id) {
  return preferences.bindings.find(row => row?.id === id && typeof row.directory === 'string' &&
    directoryKey(row.directory) === directoryKey(directory));
}

export function applyPreferences(spec, preferences, host) {
  const enabled = preferences.autoMemory[spec.id];
  if (typeof enabled === 'boolean') spec.autoMemoryEnabled = enabled;
  const roots = spec.workspaceDirs;
  spec.paused = spec.id !== 'default' && roots.length > 0 &&
    roots.every(root => preferenceFor(preferences, root, spec.id)?.enabled === false);
  if (roots.length !== 1 || spec.id === 'default') return;
  const record = preferenceFor(preferences, roots[0], spec.id);
  if (record?.generated) spec.name = host.get(directoryKey(roots[0]))?.name || record.name || basename(roots[0]) || roots[0];
}

// A session ID alone must not authorize a different library after a manual
// reconfiguration. Neither dialogue, credentials nor raw session IDs are saved.
function storageIdentity(space) {
  return hash(JSON.stringify([space.id, space.managed, space.legacy, space.dataDir, space.endpoint,
    space.tokenFile, space.tokenDigest || space.authToken]));
}

export class SessionBindings {
  #directory;
  #profile;
  #cache = new WeakMap();

  constructor({ rootDir, baseDir }) {
    this.#directory = join(rootDir, 'control', 'sessions');
    this.#profile = baseDir ? workspaceKey(resolve(baseDir)) : '';
  }

  #file(id) {
    return direct(join(this.#directory, hash(JSON.stringify([this.#profile, id])) + '.json'));
  }

  read(id, cwd) {
    const file = this.#file(id);
    if (!existsSync(file)) return null;
    const pin = readPrivate(file);
    if (pin?.version !== 1 || typeof pin.id !== 'string' || typeof pin.identity !== 'string' ||
        pin.workspace !== (cwd ? directoryKey(cwd) : null)) throw new Error('Invalid Steno session binding');
    return pin;
  }

  bind(session, select, spaces) {
    const { id, header: { cwd } } = session;
    const workspace = cwd ? directoryKey(cwd) : null;
    const cached = this.#cache.get(session);
    if (cached && (cached.id !== id || cached.pin.workspace !== workspace)) {
      throw new Error('Steno session identity changed');
    }
    let pin = cached?.pin ?? this.read(id, cwd);
    if (!pin) {
      const selected = select();
      if (selected.invalidConfig) return selected;
      pin = { version: 1, id: selected.id, workspace, identity: storageIdentity(selected) };
      mkdirSync(direct(this.#directory), { recursive: true, mode: 0o700 });
      const file = this.#file(id);
      const owner = acquireLease(file + '.lock');
      try {
        const prior = this.read(id, cwd);
        if (prior) pin = prior;
        else writeState(file, pin);
      } finally {
        unlinkSync(owner());
      }
    }
    this.#cache.set(session, { id, pin });
    return this.resolve(pin, spaces);
  }

  resolve(pin, spaces) {
    const space = spaces.get(pin.id);
    if (!space || (!space.invalidConfig && storageIdentity(space) !== pin.identity)) {
      throw new Error('[' + pin.id + '] Original Steno session space unavailable');
    }
    return space;
  }
}
