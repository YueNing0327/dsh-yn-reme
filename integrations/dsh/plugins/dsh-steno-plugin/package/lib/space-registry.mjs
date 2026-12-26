import { createHash } from 'node:crypto';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { createAutoMemory } from './auto-memory.mjs';
import { startBackend } from './backend.mjs';
import { StenoClient } from './client.mjs';
import { resolveConfig, unwrapVolatile } from './config.mjs';
import { createHotLayerController } from './hot-layer.mjs';
import { matchSession, planSpaces, verifyHotDirectory } from './space-plan.mjs';

function sameBackend(a, b) {
  return ['managed', 'legacy', 'endpoint', 'dataDir', 'tokenFile', 'tokenDigest', 'autoDreamEnabled', 'dreamCron']
    .every(key => a[key] === b[key]);
}

async function stop(spaces, logger, preserve = new Set()) {
  const close = async handle => {
    try { await handle?.dispose(); }
    catch (error) { logger?.error?.('Steno shutdown: ' + error.message); }
  };
  await Promise.all(spaces.map(space => close(space.writer)));
  await Promise.all(spaces.filter(space => !preserve.has(space.backend)).map(space => close(space.backend)));
}

export class SpaceRegistry {
  #ctx;
  #env;
  #options;
  #deps;
  #runtime;
  #spaces = new Map();
  #lifetime = new AbortController();
  #pending = 0;
  #serving = false;
  #invalid;
  #closing;
  ready = Promise.resolve();

  constructor(ctx, options, deps = {}) {
    this.#ctx = ctx;
    this.#options = options;
    this.#env = deps.env ?? process.env;
    const raw = unwrapVolatile(options);
    const homeDir = deps.homeDir || homedir();
    const root = raw.workspaceDir || this.#env.STENO_WORKSPACE_DIR || join(homeDir, '.steno');
    const rootDir = resolve(root.replace(/^~(?=[\\/]|$)/, () => homeDir));
    this.#runtime = { homeDir, rootDir, baseDir: deps.baseDir };
    this.#deps = { ...deps, ...this.#runtime, env: this.#env, logger: ctx.logger, signal: this.#lifetime.signal };
    this.config = resolveConfig(raw, this.#env, this.#runtime);
  }

  #assertReady() {
    if (this.#closing) throw new Error('Steno registry disposed');
    if (this.#invalid) throw this.#invalid;
    if (this.#pending && !this.#serving) throw new Error('Steno spaces are being reconfigured');
  }

  list() {
    this.#assertReady();
    return [...this.#spaces.values()];
  }

  get(id) {
    this.#assertReady();
    const space = this.#spaces.get(id);
    if (!space) throw new Error('Unknown Steno space: ' + id);
    return space;
  }

  route(session) {
    const spaces = this.list();
    const space = matchSession(spaces, session, this.#ctx.sessions);
    if (space.starting) throw new Error('[' + space.id + '] Steno backend starting');
    return space;
  }

  async forTool(session, owner, readSpace, write, signal) {
    if (readSpace !== undefined && readSpace !== owner.id) {
      if (write || !owner.sharedReadSpaces.includes(readSpace)) {
        throw new Error('[' + owner.id + '] Access to requested space denied');
      }
      // A grant is not failover. A broken owner cannot read another space.
      await owner.check(signal);
      if (this.route(session) !== owner) throw new Error('Steno binding changed');
      return this.get(readSpace);
    }
    return owner;
  }

  capture(session, event) {
    try {
      const space = this.route(session);
      if (!space.writer) throw new Error('[' + space.id + '] ' + (space.fault || 'auto memory unavailable'));
      return space.writer.capture(session, event);
    } catch (error) {
      const message = 'Steno auto_memory: ' + error.message;
      this.#ctx.logger?.error?.(message);
      return { ok: false, error: message };
    }
  }

  async #update(raw) {
    if (this.#closing) return;
    const config = resolveConfig(raw, this.#env, this.#runtime);
    const specs = await planSpaces(raw, this.#env, this.#runtime);
    const old = this.#spaces;
    const keep = new Set();
    const next = new Map();
    for (const spec of specs) {
      const previous = old.get(spec.id);
      const signature = createHash('sha256').update(JSON.stringify(spec)).digest('hex');
      if (previous && !previous.fault && !spec.fault && sameBackend(previous, spec)) {
        try {
          previous.backend?.assertRunning();
          if (signature === previous.signature) {
            next.set(spec.id, previous);
            continue;
          }
          spec.backend = previous.backend;
          if (spec.backend) keep.add(spec.backend);
        } catch { /* Re-applying settings can restart a failed managed instance. */ }
      }
      spec.signature = signature;
      next.set(spec.id, spec);
    }
    const changed = [...old.values()].filter(space => space !== next.get(space.id));
    for (const space of changed) space.revoked = true;
    await stop(changed, this.#ctx.logger, keep);
    this.#spaces = next;
    this.config = config;
    // Publish the complete binding map before waiting for slow cold starts.
    // Previously active routes keep working; new sessions never see an unbound gap.
    this.#serving = this.#pending === 1;
    await Promise.all([...next.values()].map(async space => {
      if (space === old.get(space.id) || this.#closing) return;
      space.starting = true;
      space.assertAvailable = () => {
        if (space.revoked || this.#closing) throw new Error('Space binding expired');
        if (space.starting) throw new Error('Steno backend starting');
        if (space.fault) throw new Error(space.fault);
        if (space.managed) space.backend.assertRunning();
      };
      space.client = this.#deps.client && next.size === 1 && space.legacy
        ? this.#deps.client : new StenoClient(space, this.#deps);
      space.check = async signal => {
        const response = await space.client.request('health_check', {}, space, space.requestTimeoutMs, signal);
        if (!response.ok || response.metadata?.health?.healthy === false) {
          throw new Error(response.error || 'Steno [' + space.id + '] unhealthy');
        }
      };
      space.checkHot = () => {
        try { verifyHotDirectory(space); }
        catch (error) { throw new Error('[' + space.id + '] Invalid hot directory: ' + error.message); }
      };
      space.hot = createHotLayerController(space, this.#ctx.logger);
      if (!space.fault) {
        try {
          if (space.managed && !space.backend) space.backend = await startBackend(space, this.#deps);
        } catch (error) { space.fault = error.message; }
        try {
          if (!this.#closing) space.writer = createAutoMemory(space, this.#deps);
        } catch (error) { space.fault = error.message; }
      }
      space.starting = false;
      if (space.fault) this.#ctx.logger?.error?.('Steno [' + space.id + '] ' + space.fault);
    }));
  }

  update() {
    // The loader emits rather than awaits. Close routing synchronously, then
    // serialize snapshots so two rapid saves cannot exchange writers.
    if (this.#closing) return this.#closing;
    this.#serving = false;
    this.#pending++;
    let raw, invalid;
    try { raw = structuredClone(unwrapVolatile(this.#options)); }
    catch (error) { invalid = error; }
    const run = this.ready.catch(() => {}).then(() => {
      if (invalid) throw invalid;
      return this.#update(raw);
    }).then(() => {
      this.#invalid = undefined;
    }, async error => {
      const ids = [...this.#spaces.keys()].join(', ');
      this.#invalid = new Error('Steno [' + ids + '] rejected settings: ' + error.message);
      for (const space of this.#spaces.values()) space.revoked = true;
      await stop([...this.#spaces.values()], this.#ctx.logger);
      this.#spaces.clear();
      this.#ctx.logger?.error?.(this.#invalid.message);
      throw this.#invalid;
    }).finally(() => { this.#pending--; });
    this.ready = run;
    return run;
  }

  dispose() {
    if (!this.#closing) {
      this.#lifetime.abort();
      this.#closing = this.ready.catch(() => {}).then(() => stop([...this.#spaces.values()], this.#ctx.logger));
    }
    return this.#closing;
  }
}
