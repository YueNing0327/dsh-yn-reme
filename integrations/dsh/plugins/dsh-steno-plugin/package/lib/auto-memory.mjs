import { digest, openMemoryQueue } from './auto-memory-queue.mjs';

// DSH publishes synchronous session/event notifications. Keep only visible
// text, never tool calls/results, reasoning, instructions or plugin injections.
function captureMessage(event, sessionId) {
  const assistant = event.type === 'assistant/message';
  if (!assistant && event.type !== 'user/message') return;
  const message = assistant ? event.data?.message : event.data;
  if (!message || message.source?.kind === 'plugin' || event.data?.interrupted) return;
  if (!assistant && message.source?.kind !== 'user') return;

  const parts = Array.isArray(message.content) ? message.content : [];
  const text = typeof message.content === 'string' ? message.content.trim() : parts
    .filter(part => part?.type === 'text' && typeof part.text === 'string')
    .map(part => part.text.trim()).filter(Boolean).join('\n\n');
  if (!text) return;
  const role = assistant ? 'assistant' : 'user';
  const suffix = Number.isSafeInteger(event.seq) ? event.seq :
    digest(`${role}\n${message.id ?? ''}\n${text}`).slice(0, 12);
  return {
    id: `${sessionId.slice(0, 16)}-${suffix}`, role, name: role,
    content: [{ type: 'text', text }],
    created_at: new Date(Number.isFinite(event.time) ? event.time : Date.now()).toISOString(),
  };
}

function transportError(status) {
  if (status === 401 || status === 403) return `authentication failed (HTTP ${status})`;
  if (status) return `request rejected (HTTP ${status})`;
  return 'backend unavailable or timed out';
}

function sessionFailure(status) {
  return (status >= 200 && status < 300) ||
    (status >= 400 && status < 500 && ![401, 403, 404, 405, 408, 429].includes(status));
}

export function createAutoMemory(space, { logger = console } = {}) {
  const { id: spaceId, autoMemoryInterval: interval = 5 } = space;
  const enabled = space.autoMemoryEnabled === true;
  const calendar = new Intl.DateTimeFormat('en-US', {
    timeZone: space.timezone, year: 'numeric', month: '2-digit', day: '2-digit',
  });
  const turns = new WeakMap();
  const controller = new AbortController();
  const { signal } = controller;
  const retries = new Map();
  const attempts = new Map();
  const success = Object.freeze({ ok: true, spaceId });
  let queue;
  let running;
  let probe;
  let closing;
  let lastError;
  let delivered = 0;

  function failure(reason) {
    lastError = `Steno [${spaceId}] auto_memory: ${reason}`;
    if (!signal.aborted) logger?.error?.(lastError);
    return { ok: false, spaceId, error: lastError };
  }

  // Preserve FIFO per session, while a malformed request cannot starve a
  // different session. Auth/network errors back off this entire space only.
  function retry(key, message) {
    const result = failure(message);
    if (signal.aborted || retries.has(key)) return result;
    const count = attempts.get(key) || 0;
    attempts.set(key, count + 1);
    const delay = Math.min(space.autoMemoryRetryMaxMs ?? 60000,
      (space.autoMemoryRetryMs ?? 1000) * 2 ** Math.min(count, 20));
    const timer = setTimeout(() => {
      retries.delete(key);
      void drain();
    }, delay);
    timer.unref?.();
    retries.set(key, timer);
    return result;
  }

  async function run() {
    try {
      while (!signal.aborted && !retries.has('*')) {
        const record = queue.next(retries);
        if (!record) break;
        const payload = {
          request_id: record.id, session_id: record.sessionId,
          messages: record.turns.flat(), date: record.date,
        };
        let response;
        try {
          response = await space.client.request('auto_memory', payload, space, space.requestTimeoutMs, signal);
        } catch {
          // Client exceptions and server replies may contain private text.
        }
        if (signal.aborted) break;
        if (!response?.ok) {
          const status = response?.status;
          retry(sessionFailure(status) ? record.sessionId : '*', transportError(status));
          continue;
        }
        queue.acknowledge(record.id);
        attempts.delete(record.sessionId);
        attempts.delete('*');
        if (!retries.size) lastError = undefined;
        delivered++;
      }
      if (signal.aborted) return failure('stopped; pending batches retained');
      return retries.size ? { ok: false, spaceId, error: lastError } : success;
    } catch {
      return retry('*', 'queue read, ownership or acknowledgement failure');
    } finally {
      running = undefined;
    }
  }

  function drain() {
    running ??= Promise.resolve().then(run);
    return running;
  }

  // A partial turn must also report a failed bound backend, even when the
  // configured batching threshold does not yet allow a write.
  function checkPartial() {
    probe ??= Promise.resolve().then(() => space.check(signal)).then(
      () => {
        if (!retries.size) lastError = undefined;
        return success;
      },
      () => failure('backend or authentication unavailable; turn queued'),
    ).finally(() => { probe = undefined; });
    return probe;
  }

  function capture(session, event) {
    if (signal.aborted) return failure('writer stopped');
    if (!enabled) return { ...success, disabled: true };
    try {
      if (event.type === 'turn/start') {
        const sessionId = `dsh-${digest(session.id).slice(0, 24)}`;
        turns.set(session, { id: session.id, sessionId, turn: event.data?.turn, messages: [] });
        return success;
      }
      const current = turns.get(session);
      if (!current) return success;
      if (current.id !== session.id) {
        turns.delete(session);
        return failure('session identity changed');
      }
      const { sessionId, messages } = current;
      if (event.type !== 'turn/end') {
        const message = captureMessage(event, sessionId);
        if (message) messages.push(message);
        return success;
      }
      turns.delete(session);
      if (current.turn !== event.data?.turn ||
          !['completed', 'max-tokens'].includes(event.data?.reason?.kind) ||
          !messages.some(item => item.role === 'user') ||
          !messages.some(item => item.role === 'assistant')) return success;

      const latest = messages.map(item => item.created_at).sort().at(-1);
      const parts = calendar.formatToParts(new Date(latest));
      const date = ['year', 'month', 'day'].map(unit => parts.find(part => part.type === unit).value).join('-');
      const sealed = queue.append(sessionId, date, messages, interval);
      const delivery = drain();
      if (sealed) return delivery;
      return Promise.all([delivery, checkPartial()]).then(([result, check]) => result.ok ? check : result);
    } catch {
      turns.delete(session);
      return failure('capture or queue persistence failed');
    }
  }

  function flush() {
    if (signal.aborted) return failure('writer stopped');
    if (!enabled) return { ...success, disabled: true };
    try {
      queue.flush();
      return drain();
    } catch {
      return failure('queue flush failed');
    }
  }

  function status() {
    return {
      spaceId, enabled, interval, running: Boolean(running), delivered, lastError,
      ...(queue?.stats() ?? { queuedTurns: 0, pendingBatches: 0 }),
    };
  }

  async function stop() {
    controller.abort();
    for (const timer of retries.values()) clearTimeout(timer);
    retries.clear();
    await Promise.all([running, probe]);
    queue?.close();
  }

  if (enabled) {
    try {
      queue = openMemoryQueue(space);
      if (queue.stats().pendingBatches) {
        queue.flush();
        void drain();
      }
    } catch {
      queue?.close();
      throw new Error(failure('cannot open queue (busy, invalid or foreign binding)').error);
    }
  }

  return { capture, status, flush, dispose: () => closing ??= stop() };
}
