import { createHash, randomUUID } from 'node:crypto';
import {
  closeSync, existsSync, fsyncSync, lstatSync, mkdirSync, openSync, readdirSync,
  readFileSync, realpathSync, renameSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { join } from 'node:path';
import { acquireLease } from './lease.mjs';

export function digest(value) {
  return createHash('sha256').update(value).digest('hex');
}

function binding(space) {
  // Do not replay to a replacement instance even if it reused the old
  // loopback address and token *path*. Never put credentials in a record.
  const credential = space.tokenDigest || (space.authToken && digest(space.authToken));
  return digest(JSON.stringify([space.id, space.endpoint, space.dataDir, space.tokenFile, credential]));
}

function validMessage(message) {
  return typeof message.id === 'string' && ['user', 'assistant'].includes(message.role) &&
    Array.isArray(message.content) && message.content.length > 0 &&
    message.content.every(part => part.type === 'text' && typeof part.text === 'string');
}

function validModelBinding(value) {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
}

// Persist each turn before starting any network work. Only metadata is kept
// in memory while the backend is offline. A sealed request never changes.
export function openMemoryQueue(space, { inspectOnly = false } = {}) {
  const directory = join(space.dataDir, 'queue');
  const key = binding(space);
  let entries = new Map();
  const partials = new Map();
  let latest = 0;

  if (inspectOnly) {
    if (!existsSync(directory)) return { queuedTurns: 0, pendingBatches: 0 };
  } else {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
  }
  const real = join(realpathSync.native(space.dataDir), 'queue');
  function checkDirectory() {
    if (realpathSync.native(directory) !== real || !lstatSync(directory).isDirectory()) {
      throw new Error('queue directory changed');
    }
  }
  checkDirectory();
  const owner = inspectOnly ? undefined : acquireLease(join(directory, '.lock'));

  function assertOwner() {
    checkDirectory();
    owner?.();
    if (binding(space) !== key) throw new Error('queue binding changed');
  }

  function close() {
    if (!owner) return;
    checkDirectory();
    unlinkSync(owner());
  }

  function file(id) {
    return join(directory, `autobatch-${id}.json`);
  }

  function read(id) {
    assertOwner();
    try {
      if (!/^[0-9a-f-]{36}$/.test(id)) throw new Error();
      const info = lstatSync(file(id));
      if (!info.isFile() || info.nlink !== 1) throw new Error();
      const record = JSON.parse(readFileSync(file(id), 'utf8'));
      const supported = record.version === 1 ? record.modelBinding === undefined :
        record.version === 2 && validModelBinding(record.modelBinding);
      if (!supported || record.id !== id || record.binding !== key ||
          (entries.has(id) && entries.get(id).modelBinding !== record.modelBinding) ||
          typeof record.sealed !== 'boolean' || !Number.isSafeInteger(record.order) ||
          !/^dsh-[a-f0-9]{24}$/.test(record.sessionId) || !/^\d{4}-\d{2}-\d{2}$/.test(record.date) ||
          !Array.isArray(record.turns) || record.turns.length === 0 ||
          !record.turns.every(turn => Array.isArray(turn) && turn.length && turn.every(validMessage))) {
        throw new Error();
      }
      return record;
    } catch {
      // Never log JSON parser snippets: they may contain user messages.
      throw new Error('invalid or foreign auto-memory batch');
    }
  }

  function index({ id, sessionId, date, sealed, order, turns, modelBinding }) {
    latest = Math.max(latest, order);
    entries.set(id, { sessionId, order, count: turns.length, sealed, date, modelBinding });
    if (!sealed) partials.set(sessionId, id);
    else if (partials.get(sessionId) === id) partials.delete(sessionId);
  }

  function write(record) {
    assertOwner();
    const temporary = join(directory, `.${randomUUID()}.tmp`);
    const fd = openSync(temporary, 'wx', 0o600);
    try {
      try {
        writeFileSync(fd, JSON.stringify(record));
        fsyncSync(fd);
      } finally {
        closeSync(fd);
      }
      renameSync(temporary, file(record.id));
    } finally {
      if (existsSync(temporary)) unlinkSync(temporary);
    }
    index(record);
  }

  try {
    for (const name of readdirSync(directory)) {
      if (!name.startsWith('autobatch-') || !name.endsWith('.json')) continue;
      const record = read(name.slice('autobatch-'.length, -5));
      if (!record.sealed && partials.has(record.sessionId)) throw new Error('duplicate partial batch');
      index(record);
    }
    entries = new Map([...entries].sort((a, b) => a[1].order - b[1].order));
  } catch (error) {
    close();
    throw error;
  }

  function seal(id) {
    write({ ...read(id), sealed: true });
  }

  function append(sessionId, date, messages, interval, modelBinding) {
    if (modelBinding !== undefined && !validModelBinding(modelBinding)) throw new Error('invalid model binding');
    const partial = partials.get(sessionId);
    const info = entries.get(partial);
    if (info && (info.date !== date || info.modelBinding !== modelBinding)) seal(partial);
    // Older writers must refuse host-bound batches, not silently deliver
    // them using a different account. Ordinary v1 queues remain unchanged.
    const record = partials.has(sessionId) ? read(partial) : {
      version: modelBinding ? 2 : 1, modelBinding, binding: key,
      id: randomUUID(), order: Math.max(latest + 1, Date.now()),
      sessionId, date, turns: [],
    };
    record.turns.push(messages);
    record.sealed = record.turns.length >= interval;
    write(record);
    return record.sealed;
  }

  function next(blocked) {
    assertOwner();
    for (const [id, info] of entries) {
      if (!info.sealed || blocked.has(info.sessionId)) continue;
      const record = read(id);
      if (!record.sealed || record.sessionId !== info.sessionId) throw new Error('batch changed');
      return record;
    }
  }

  function acknowledge(id) {
    assertOwner();
    unlinkSync(file(id));
    entries.delete(id);
  }

  function flush() {
    for (const id of partials.values()) seal(id);
  }

  function stats() {
    let queuedTurns = 0;
    for (const info of entries.values()) queuedTurns += info.count;
    return { queuedTurns, pendingBatches: entries.size };
  }

  // Disabled writers report retained work without creating a directory,
  // taking a lease, sealing batches or retaining any dialogue in memory.
  return inspectOnly ? stats() : { append, next, acknowledge, flush, stats, close };
}
