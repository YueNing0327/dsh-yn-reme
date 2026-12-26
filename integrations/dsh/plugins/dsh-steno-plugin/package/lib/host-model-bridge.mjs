import { createHash } from 'node:crypto';
import { callHostModel } from './host-model.mjs';

const provider = 'deepseek-account';
const denied = '0'.repeat(64);
export { denied as unboundModel };
const digest = value => createHash('sha256').update(value).digest('hex');
const unavailable = Object.freeze({ ok: false, status: 409, modelUnconfigured: true });

function eligible(llm) {
  return llm?.listProviders?.().some(row => row.id === provider && row.name === 'DeepSeek Account') &&
    typeof llm.prepareCall === 'function';
}

function route(session) {
  const config = session.requestHeader?.()?.config;
  const current = session.requestContext?.();
  if (config?.provider === provider && typeof config.model === 'string' && config.model.trim() &&
      current?.provider === provider && current.model === config.model) return config.model;
}

// Never read a credential or an API key. In rc.5 userId is present only when
// the cached profile belongs to the *current* grant. Scope it to the issuer:
// two deployments might assign the same account number to different users.
async function accountIdentity(ctx) {
  const account = ctx.get('deepseekAccount');
  const [state, identity] = await Promise.all([account.getState(), account.getDeviceIdentity()]);
  if (state.status !== 'credential-stored' || typeof identity?.userId !== 'string' || !identity.userId) return;
  const issuer = new URL(state.links.usageUrl);
  if (issuer.protocol !== 'https:' || issuer.username || issuer.password) return;
  return digest(JSON.stringify([issuer.origin, identity.userId]));
}

// A model binding is separate from the queue's backend binding. Only a hash
// survives in the batch. On resume, verify the same live session, space,
// deployment, account and exact route again. Never choose a catalog default.
export function createHostModel(ctx, space) {
  try {
    if (typeof ctx?.on !== 'function' || !ctx.sessions?.list || !ctx.sessions?.get ||
        !eligible(ctx.get('llm')) || !ctx.get('deepseekAccount')?.getDeviceIdentity) return;
  } catch { return; }

  let lifetime = new AbortController();
  let identity;
  let lastSession;
  const removers = [];

  function invalidate() {
    const old = lifetime;
    lifetime = new AbortController();
    identity = lastSession = undefined;
    old.abort();
  }

  function dispose() {
    lifetime.abort();
    for (const remove of removers.splice(0)) remove();
  }

  // rc.5 publishes these changes synchronously, before another asynchronous
  // adapter request can be dispatched. This also cancels an awaiting stream.
  try {
    for (const event of ['credentials/record-updated', 'deepseek-account/signed-out', 'llm/adapters-updated']) {
      removers.push(ctx.on(event, invalidate, { prepend: true }));
    }
    removers.push(ctx.on('internal/service', name => {
      if (['credentials', 'llm', 'deepseekAuth', 'deepseekAccount', 'sessions'].includes(name)) invalidate();
    }, { prepend: true }));
  } catch {
    dispose();
    return;
  }

  async function refresh() {
    const epoch = lifetime;
    const current = await accountIdentity(ctx).catch(() => undefined);
    if (epoch !== lifetime || epoch.signal.aborted) return;
    if (identity && current !== identity) invalidate();
    identity = current;
    return current;
  }

  function begin(session) {
    void refresh();
    return { session, epoch: lifetime, seq: session.seq };
  }

  function binding(session, model) {
    return digest(JSON.stringify([space.id, session.id, session.header?.cwd, identity, provider, model]));
  }

  function finish(turn, session) {
    lastSession = undefined;
    try {
      if (!identity || turn?.epoch !== lifetime || lifetime.signal.aborted || turn.session !== session ||
          ctx.sessions.get(session.id) !== session || !eligible(ctx.get('llm'))) return denied;
      const model = route(session);
      if (!model) return denied;
      // A new agent may establish its first request/header *after* turn/start.
      // Reject a mixed-route turn instead of replaying it under the last model.
      for (const event of session.snapshotEvents?.(turn.seq) ?? []) {
        let config;
        if (event.type === 'request/header') config = event.data?.header?.config;
        else if (event.type === 'assistant/message' && event.data?.message?.source) {
          // A step can reuse its previous request header without re-emitting it.
          config = event.data.message.source;
        } else continue;
        if (config?.provider !== provider || config.model !== model) return denied;
      }
      lastSession = session;
      return binding(session, model);
    } catch { return denied; }
  }

  async function deliver(expected, payload, signal, send) {
    if (!expected || expected === denied) return unavailable;
    const epoch = lifetime;
    const guard = AbortSignal.any([epoch.signal, signal, AbortSignal.timeout(space.requestTimeoutMs ?? 90000)]);
    let resume;
    try {
      if (!await refresh() || guard.aborted) return unavailable;
      const session = ctx.sessions.list().find(item => 'dsh-' + digest(item.id).slice(0, 24) === payload.session_id);
      const model = session && route(session);
      const authorized = () => !guard.aborted && model && identity && eligible(ctx.get('llm')) &&
        ctx.sessions.get(session.id) === session && route(session) === model && binding(session, model) === expected;
      if (!authorized()) return unavailable;
      lastSession = session;
      const reply = completion => send({ request_id: payload.request_id, stenoResume: resume, completion });
      let response = await send(payload);
      // Each continuation is a one-use capability for this worker's waiting
      // auto_memory job, never a renderer RPC or a second listening port.
      while (response?.ok && response.metadata?.stenoPrompt) {
        const prompt = response.metadata.stenoPrompt;
        if (!prompt.resume || prompt.request_id !== payload.request_id) throw new Error('Invalid continuation');
        resume = prompt.resume;
        if (!await refresh() || !authorized()) throw new Error('Stale route');
        const completion = await callHostModel({ llm: ctx.get('llm'), model, body: prompt.body, signal: guard });
        if (!authorized()) throw new Error('Stale route');
        response = await reply(completion);
        resume = undefined;
      }
      return response;
    } catch {
      if (resume && !signal.aborted) {
        try { await send({ request_id: payload.request_id, stenoResume: resume, completion: null }); }
        catch { /* The worker also expires abandoned continuations. */ }
      }
      return epoch.signal.aborted ? unavailable : { ok: false, status: 422 };
    }
  }

  return {
    ready: refresh(), begin, finish, deliver, dispose,
    get configured() {
      try {
        return Boolean(identity && lastSession && ctx.sessions.get(lastSession.id) === lastSession &&
          route(lastSession) && eligible(ctx.get('llm')));
      } catch { return false; }
    },
  };
}
