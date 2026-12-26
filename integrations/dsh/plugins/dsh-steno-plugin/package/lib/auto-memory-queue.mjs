import { createHash, randomUUID } from 'node:crypto';
import {
  closeSync, existsSync, fstatSync, fsyncSync, lstatSync, mkdirSync, openSync, readdirSync,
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
  const isolated = { quarantinedBatches: 0, quarantinedTurns: 0, unreadableDeadLetters: 0 };
  let latest = 0;

  // Keep no text in the journal. Include stable host event IDs so
  // identical sentences in distinct turns remain distinct memories.
  const receipts = join(directory, 'accepted.turns');
  const known = new Set();
  const fingerprint = (sessionId, messages) => digest(JSON.stringify([
    sessionId, messages.map(message => [message.id, message.role, message.content]),
  ]));

  function journal(mode, action) {
    assertOwner();
    const stat = lstatSync(receipts, { throwIfNoEntry: false });
    if (!stat && mode === 'r') return;
    if (stat && (!stat.isFile() || stat.nlink !== 1)) throw new Error('Unsafe turn journal');
    const fd = openSync(receipts, stat ? mode : 'ax', 0o600);
    try {
      const actual = fstatSync(fd);
      if (!actual.isFile() || actual.nlink !== 1 ||
          (stat && (stat.dev !== actual.dev || stat.ino !== actual.ino))) throw new Error('Turn journal changed');
      action(fd);
    } finally {
      closeSync(fd);
    }
  }

  if (inspectOnly) {
    if (!existsSync(directory)) return { queuedTurns: 0, pendingBatches: 0, ...isolated };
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

  function read(id, deadName) {
    assertOwner();
    try {
      if (!/^[0-9a-f-]{36}$/.test(id)) throw new Error();
      const path = deadName ? join(directory, deadName) : file(id);
      const info = lstatSync(path);
      if (!info.isFile() || info.nlink !== 1) throw new Error();
      const record = JSON.parse(readFileSync(path, 'utf8'));
      // Dead letters from a retired binding are neither pending nor ours to deduplicate.
      if (deadName && /^[a-f0-9]{64}$/.test(record.binding) && record.binding !== key) return;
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
      // A damaged archive is not an active batch. Leave it untouched; live
      // records, lease checks and queue binding checks still fail closed.
      if (deadName) {
        isolated.unreadableDeadLetters++;
        return;
      }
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
    journal('r', fd => {
      for (const line of readFileSync(fd, 'utf8').split('\n')) {
        if (!line) continue;
        if (!/^[0-9a-f]{64}$/.test(line)) throw new Error('Invalid turn journal');
        known.add(line);
      }
    });
    const pending = [];
    for (const name of readdirSync(directory)) {
      const dead = /^dead-(?:unbound|http-\d{3})-([0-9a-f-]{36})\.json$/.exec(name);
      if (dead) {
        const record = read(dead[1], name);
        if (record) {
          isolated.quarantinedBatches++;
          isolated.quarantinedTurns += record.turns.length;
          for (const turn of record.turns) pending.push(fingerprint(record.sessionId, turn));
        }
        continue;
      }
      if (!name.startsWith('autobatch-') || !name.endsWith('.json')) continue;
      const record = read(name.slice('autobatch-'.length, -5));
      const hashes = record.turns.map(turn => fingerprint(record.sessionId, turn));
      if (record.sealed && hashes.every(hash => known.has(hash))) {
        // Restart after the receipt was synced but before unlink completed.
        if (!inspectOnly) unlinkSync(file(record.id));
        continue;
      }
      pending.push(...hashes);
      if (!record.sealed && partials.has(record.sessionId)) throw new Error('duplicate partial batch');
      index(record);
    }
    for (const hash of pending) known.add(hash);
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
    const hash = fingerprint(sessionId, messages);
    if (known.has(hash)) return 'duplicate';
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
    known.add(hash);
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
    const record = read(id);
    const lines = record.turns.map(turn => fingerprint(record.sessionId, turn) + '\n').join('');
    journal('a', fd => {
      writeFileSync(fd, lines);
      fsyncSync(fd);
    });
    assertOwner();
    unlinkSync(file(id));
    entries.delete(id);
  }

  function reject(id, reason) {
    const record = read(id);
    if (!record.sealed || !/^(?:unbound|http-\d{3})$/.test(reason)) throw new Error('invalid batch rejection');
    // One retry for an explicit payload rejection, even across restarts.
    // A turn captured without a binding can never acquire one retroactively.
    if (reason !== 'unbound' && record.payloadRejected !== true) {
      write({ ...record, payloadRejected: true });
      return false;
    }
    // A single rename retains the original private batch, outside the replay
    // namespace (including older writers). Never forge an acceptance receipt.
    const path = join(directory, `dead-${reason}-${id}.json`);
    if (existsSync(path)) throw new Error('duplicate dead letter');
    renameSync(file(id), path);
    entries.delete(id);
    isolated.quarantinedBatches++;
    isolated.quarantinedTurns += record.turns.length;
    return true;
  }

  function flush() {
    for (const id of partials.values()) seal(id);
  }

  function stats() {
    let queuedTurns = 0;
    for (const info of entries.values()) queuedTurns += info.count;
    return { queuedTurns, pendingBatches: entries.size, ...isolated };
  }

  // Disabled writers report retained work without creating a directory,
  // taking a lease, sealing batches or retaining any dialogue in memory.
  return inspectOnly ? stats() : { append, next, acknowledge, reject, flush, stats, close };
}
