import { digest, openMemoryQueue } from './auto-memory-queue.mjs';
import { unboundModel } from './host-model-bridge.mjs';

// Never treat a field supplied by a client or bridge as a local rejection reason.
const batchRejection = Symbol('batchRejection');

// DSH publishes synchronous session/event notifications. Keep only visible
// text, never tool calls/results, reasoning, instructions or plugin injections.
function captureMessage(event, sessionId, turn) {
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
    digest(`${turn ?? event.time ?? ''}\n${role}\n${message.id ?? ''}\n${text}`).slice(0, 12);
  return {
    id: `${sessionId.slice(0, 16)}-${suffix}`, role, name: role,
    content: [{ type: 'text', text }],
    created_at: new Date(Number.isFinite(event.time) ? event.time : Date.now()).toISOString(),
  };
}

function transportError(status) {
  if (status === 401 || status === 403) return `authentication failed (HTTP ${status})`;
  if (Number.isInteger(status) && status >= 100 && status <= 599) return `request rejected (HTTP ${status})`;
  return 'backend unavailable or timed out';
}

function sessionFailure(status) {
  return (status >= 200 && status < 300) ||
    (status >= 400 && status < 500 && ![401, 403, 404, 405, 408, 429].includes(status));
}

export function createAutoMemory(space, { logger = console, env = process.env } = {}) {
  const { id: spaceId, autoMemoryInterval: interval = 5 } = space;
  let enabled = space.autoMemoryEnabled === true;
  let paused = space.paused === true;
  // The worker's actual startup flag takes precedence over inherited settings.
  // An external service's model is not described by the desktop environment.
  const missingModel = () => space.managed && !(space.backend?.llmConfigured ??
    Boolean(env.LLM_API_KEY?.trim() || env.LLM_BASE_URL?.trim() || env.LLM_BACKEND === 'ollama'));
  const missingRoutes = new Set();
  const calendar = new Intl.DateTimeFormat('en-US', {
    timeZone: space.timezone, year: 'numeric', month: '2-digit', day: '2-digit',
  });
  let turns = new WeakMap();
  const controller = new AbortController();
  const { signal } = controller;
  const retries = new Map();
  const attempts = new Map();
  const success = Object.freeze({ ok: true, spaceId });
  let queue;
  let retained = {
    queuedTurns: 0, pendingBatches: 0, quarantinedBatches: 0, quarantinedTurns: 0, unreadableDeadLetters: 0,
  };
  let running;
  let probe;
  let closing;
  let lastError = null;
  let delivered = 0;

  const canDeliver = () => enabled && !paused && !signal.aborted;
  const suspended = () => enabled ? { ...success, paused: true } : { ...success, disabled: true };
  const errorReceipt = () => ({ ok: false, spaceId, error: `Steno [${spaceId}] auto_memory: ${lastError}` });

  function failure(reason) {
    // Keep internal identifiers out of the UI-facing status. Only emit a
    // controlled diagnostic; backend errors may include credentials or text.
    lastError = reason;
    const result = errorReceipt();
    if (!signal.aborted) logger?.error?.(result.error);
    return result;
  }

  // Preserve FIFO per session, while a malformed request cannot starve a
  // different session. Auth/network errors back off this entire space only.
  function retry(key, message) {
    const result = failure(message);
    if (!canDeliver() || retries.has(key)) return result;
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

  async function send(record) {
    if (record.modelBinding === unboundModel) return { ok: false, [batchRejection]: 'unbound' };
    const payload = {
      request_id: record.id, session_id: record.sessionId,
      messages: record.turns.flat(), date: record.date,
    };
    // The model bridge may wait for another invocation. Recheck the switch
    // after waiting, without treating a paused invocation as delivered.
    let dispatched = false;
    const deliver = body => {
      // Only a continuation of this already dispatched request may complete
      // (or cancel) after a switch. Disposal still aborts the entire exchange.
      const resume = typeof body?.stenoResume === 'string' && body.stenoResume.length > 0;
      if (body?.request_id !== record.id || resume !== dispatched) throw new Error('Invalid model continuation');
      if (signal.aborted || (!resume && !canDeliver())) return { suspended: true };
      dispatched = true;
      const request = space.client.request('auto_memory', body, space, space.requestTimeoutMs, signal);
      // Only the original HTTP request can establish a payload rejection.
      // Bridge exceptions (including a synthetic 422) and resumes cannot.
      return resume ? request : Promise.resolve(request).then(response =>
        !response?.ok && !response?.modelUnconfigured && [400, 413, 415, 422].includes(response?.status)
          ? { ...response, [batchRejection]: `http-${response.status}` } : response);
    };
    const hostModel = space.backend?.hostModel;
    if (hostModel) return hostModel.deliver(record.modelBinding, payload, signal, deliver);
    if (record.modelBinding) return { ok: false, status: 409, modelUnconfigured: true };
    return deliver(payload);
  }

  async function run() {
    let quarantined;
    try {
      while (canDeliver() && !retries.has('*')) {
        const record = queue.next(retries);
        if (!record) break;
        let response;
        try {
          response = await send(record);
        } catch {
          // Client exceptions and server replies may contain private text.
        }
        if (signal.aborted) break;
        if (response?.suspended) continue;
        // Do not classify every 503 (including overload) as a missing model.
        if (response?.modelUnconfigured || (response?.status === 503 && typeof response.error === 'string' &&
          response.error.endsWith('Steno auto memory requires LLM_BASE_URL or LLM_API_KEY'))) {
          missingRoutes.add(record.sessionId);
        } else {
          missingRoutes.delete(record.sessionId);
        }
        if (!response?.ok) {
          const rejection = response?.[batchRejection];
          if (rejection && queue.reject(record.id, rejection)) {
            attempts.delete(record.sessionId);
            quarantined = failure(`batch quarantined (${rejection})`);
            continue;
          }
          const status = response?.status;
          const reason = response?.modelUnconfigured ? 'original session model unavailable' : transportError(status);
          const receipt = retry(sessionFailure(status) ? record.sessionId : '*', reason);
          if (!canDeliver()) return receipt;
          continue;
        }
        // A switch stops the *next* send, not the acknowledgement of a send
        // already accepted by this exact backend. Never redirect or re-issue it.
        queue.acknowledge(record.id);
        attempts.delete(record.sessionId);
        attempts.delete('*');
        if (!retries.size) lastError = null;
        delivered++;
      }
      if (signal.aborted) return failure('stopped; pending batches retained');
      if (!canDeliver()) return suspended();
      return retries.size ? errorReceipt() : quarantined ?? success;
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
    probe ??= Promise.resolve().then(() => canDeliver() && space.check(signal)).then(
      () => {
        if (!canDeliver()) return suspended();
        if (!attempts.size) lastError = null;
        return success;
      },
      () => failure('backend or authentication unavailable; turn queued'),
    ).finally(() => { probe = undefined; });
    return probe;
  }

  function capture(session, event) {
    if (signal.aborted) return failure('writer stopped');
    if (!enabled) return suspended();
    try {
      if (event.type === 'turn/start') {
        const sessionId = `dsh-${digest(session.id).slice(0, 24)}`;
        const hostModel = space.backend?.hostModel;
        turns.set(session, {
          id: session.id, sessionId, turn: event.data?.turn, messages: [],
          hostModel, modelTurn: hostModel?.begin(session),
        });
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
        const message = captureMessage(event, sessionId, current.turn);
        if (message && !messages.some(existing => existing.id === message.id)) messages.push(message);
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
      const hostModel = space.backend?.hostModel;
      const modelBinding = current.hostModel || hostModel
        ? hostModel?.finish(current.hostModel === hostModel ? current.modelTurn : undefined, session) ?? unboundModel
        : undefined;
      const sealed = queue.append(sessionId, date, messages, modelBinding === unboundModel ? 1 : interval, modelBinding);
      if (sealed === 'duplicate') return { ...success, duplicate: true };
      if (paused) return suspended();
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
    if (!canDeliver()) return suspended();
    try {
      queue.flush();
      return drain();
    } catch {
      return failure('queue flush failed');
    }
  }

  function status() {
    const stats = queue?.stats() ?? retained;
    const autoMemoryState = !enabled ? 'disabled' : paused ? 'paused_by_switch' :
      missingModel() || missingRoutes.size ? 'model_unconfigured' : lastError ? 'delivery_failed' : 'running';
    return {
      spaceId, enabled, interval, running: Boolean(running), delivered, lastError,
      autoMemoryEnabled: enabled, autoMemoryState, pendingCount: stats.queuedTurns, ...stats,
    };
  }

  function cancelRetries() {
    for (const timer of retries.values()) clearTimeout(timer);
    retries.clear();
    attempts.clear();
  }

  function reportDeadLetters({ unreadableDeadLetters }) {
    if (unreadableDeadLetters) {
      logger?.error?.(`Steno [${spaceId}] auto_memory: ${unreadableDeadLetters} unreadable dead letter(s) retained`);
    }
  }

  function open() {
    if (queue) return;
    try {
      queue = openMemoryQueue(space);
      reportDeadLetters(queue.stats());
    } catch {
      queue?.close();
      queue = undefined;
      throw new Error(failure('cannot open queue (busy, invalid or foreign binding)').error);
    }
  }

  function setPaused(value) {
    if (signal.aborted) return failure('writer stopped');
    if (typeof value !== 'boolean') throw new TypeError('Expected a boolean');
    if (paused === value) return canDeliver() ? success : suspended();
    paused = value;
    // Keep unfinished turns: old sessions still belong to this writer.
    if (!canDeliver()) cancelRetries();
    return flush();
  }

  function setEnabled(value) {
    if (signal.aborted) return failure('writer stopped');
    if (typeof value !== 'boolean') throw new TypeError('Expected a boolean');
    if (enabled === value) return canDeliver() ? success : suspended();
    if (value) open();
    else {
      // Never reconstruct a turn across a period of disabled collection.
      turns = new WeakMap();
      cancelRetries();
    }
    enabled = value;
    return flush();
  }

  async function stop() {
    controller.abort();
    cancelRetries();
    await Promise.all([running, probe]);
    queue?.close();
  }

  if (enabled) {
    open();
    try {
      if (!paused && queue.stats().pendingBatches) {
        queue.flush();
        void drain();
      }
    } catch {
      queue.close();
      throw new Error(failure('cannot open queue (busy, invalid or foreign binding)').error);
    }
  } else if (space.dataDir) {
    try {
      retained = openMemoryQueue(space, { inspectOnly: true });
      reportDeadLetters(retained);
    } catch { failure('cannot inspect retained queue'); }
  }

  return { capture, status, flush, setPaused, setEnabled, dispose: () => closing ??= stop() };
}
