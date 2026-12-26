// node tests/real-spaces-lifecycle.mjs NEW_OUTPUT_DIR PYTHON [INSTALLED_PACKAGE]
// Native Cordis + DSH session events + real Python workers. Only workspace
// metadata and model providers are fixtures; no desktop profile is consulted.
import assert from "node:assert/strict";
import { once } from "node:events";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  appendTurn,
  assertStopped,
  auditTraffic,
  batches,
  host,
  read,
  sha,
  token,
  verifyWheel,
} from "./real-spaces-host.mjs";
import { isolatedEnvironment, localModels } from "./real-spaces-models.mjs";

const [output, interpreter, installed] = process.argv.slice(2);
assert(
  output && interpreter,
  "Expected NEW_OUTPUT_DIR PYTHON [INSTALLED_PACKAGE]",
);
const root = resolve(output);
mkdirSync(root, { mode: 0o700 });
const pkg = installed
  ? resolve(installed)
  : fileURLToPath(new URL("..", import.meta.url));
const suite = await import(pathToFileURL(join(pkg, "index.mjs")).href);
const directory = join(root, "project");
mkdirSync(directory);
const models = await localModels();
const env = isolatedEnvironment(root, resolve(interpreter), models.base);
const audit = auditTraffic(root, env);
const report = {
  package: pkg,
  models: models.stats,
  launches: audit.launches,
  stopped: [],
  states: [],
};
const path = "digest/owner.md";
const spoken = "STENONOTEPRIVATE";
const shared = "STENONOTEDEFAULT";
const onWire = "STENOAUTOINFLIGHT";
const alreadyQueued = "STENOAUTOBEFORECLOSE";
const pending = "STENOAUTOPAUSED";
const after = "STENOAUTODEFAULT";
const workspace = { id: "fixture-project", path: directory, title: "Original" };
const rows = [workspace];
const saved = {};
let hold;
const transport = {
  ...audit,
  async fetchImpl(url, options) {
    const response = await audit.fetchImpl(url, options);
    if (hold) await hold(new URL(url));
    return response;
  },
};

function phase(label) {
  console.log(label);
  report.phase = label;
  audit.setPhase(label);
  writeFileSync(
    join(root, "results.json"),
    JSON.stringify(report, null, 2) + "\n",
  );
}

function identity(space) {
  return {
    id: space.id,
    dataDir: space.dataDir,
    endpoint: space.endpoint,
    tokenSHA256: sha(token(space)),
  };
}

function queue(space, marker = "") {
  return batches(space)
    .map((file) => read(join(space.dataDir, "queue", file)))
    .filter((entry) => entry.includes(marker))
    .map(sha)
    .sort();
}

function tool(app, session, name, args) {
  return app.tools.get(name).execute(args, {
    agent: { session },
    signal: new AbortController().signal,
  });
}

function write(app, session, content, target = path) {
  return tool(app, session, "steno_write", {
    path: target,
    name: "Owner",
    description: "Lifecycle",
    content,
  });
}

function search(app, session, query) {
  return tool(app, session, "steno_search", { query });
}

async function active(app, session, expected) {
  const result = await app.workspaces.activeSession({ sessionId: session.id });
  assert(result.ok);
  assert.equal(result.activeSessionSpace.id, expected.id);
  assert.equal(app.registry.route(session).id, expected.id);
}

async function state(app, session, space, expected, count = 0) {
  const snapshot = await app.workspaces.overview({ sessionId: session.id });
  assert(snapshot.ok);
  const row = snapshot.spaces.find((item) => item.id === space.id);
  assert(row);
  const {
    spaceStatus,
    autoMemoryState,
    pendingCount,
    autoMemoryEnabled,
    lastError,
    dreamEnabled,
  } = row;
  report.states.push({
    id: space.id,
    spaceStatus,
    autoMemoryState,
    pendingCount,
    autoMemoryEnabled,
    dreamEnabled,
  });
  assert.equal(autoMemoryState, expected);
  assert.equal(pendingCount, count);
  assert.equal(autoMemoryEnabled, expected !== "disabled");
  assert.equal(dreamEnabled, false);
  assert.equal(
    spaceStatus,
    expected === "paused_by_switch" ? "paused" : "ready",
  );
  assert(lastError === null || typeof lastError === "string");
  assert(!JSON.stringify(snapshot).includes(token(space)));
  assert(!JSON.stringify(snapshot).includes(space.endpoint));
  assert.equal(snapshot.activeSessionSpace.id, app.registry.route(session).id);
  return snapshot.workspaces.find(
    (item) => item.key === snapshot.currentWorkspaceKey,
  );
}

async function toggle(app, enabled, restored = false) {
  const result = await app.workspaces.setIndependent({ directory, enabled });
  assert(result.ok, JSON.stringify(result.error));
  assert.equal(result.effectiveFrom, "new_session");
  assert.equal(result.existingSessionsUnchanged, true);
  assert.equal(result.enabled, enabled);
  if (enabled) assert.equal(result.restored, restored);
  audit.use(app.registry);
  return result.spaceId;
}

async function managed(config, test) {
  const sessions = new Map();
  workspace.sessionIds = [];
  workspace.getSessionHeaders = () =>
    [...sessions.values()].map((session) => session.header);
  const app = await host(
    suite,
    config,
    transport,
    {},
    {
      list: () => rows,
      get: (id) => rows.find((row) => row.id === id),
    },
  );
  const create = (id, createdAt) => {
    const session = app.session(id, directory, createdAt);
    sessions.set(id, session);
    workspace.sessionIds.push(id);
    return session;
  };
  let workers;
  try {
    assert.equal(app.workspaces.typertRemote.namespace, "stenoWorkspaces");
    await test(app, create, app.registry.get("default"));
  } finally {
    workers = app.registry
      .list()
      .filter((space) => space.backend)
      .map((space) => ({ ...space, pid: space.backend.pid }));
    await app.dispose();
  }
  for (const worker of workers)
    report.stopped.push(await assertStopped(worker));
  assert.equal(audit.children.size, 0);
}

// Jobs really complete on the wire. Hold the requested HTTP responses
// before the plugin consumes them to exercise the race deterministically.
async function holdResponses(originMatches, jobs, begin, during) {
  const waiting = new Set(jobs);
  let notify, release;
  const ready = new Promise((resolve) => {
    notify = resolve;
  });
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  hold = async (url) => {
    if (!originMatches(url.origin) || !waiting.delete(url.pathname.slice(1)))
      return;
    if (!waiting.size) notify();
    await gate;
  };
  const pendingRequest = begin();
  let timer;
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(
        () =>
          reject(
            new Error(
              waiting.size
                ? "Missing jobs: " + [...waiting]
                : "Blocked on in-flight jobs",
            ),
          ),
        60000,
      );
    });
    await Promise.race([
      ready,
      pendingRequest.then(() => assert.fail("Response escaped the barrier")),
      deadline,
    ]);
    await Promise.race([during(), deadline]);
  } finally {
    clearTimeout(timer);
    hold = undefined;
    release();
  }
  return pendingRequest;
}

async function switchInFlight(app, old, space, queuedSession) {
  const target = "digest/in-flight.md";
  const before = audit.calls.length;
  const [found, written, receipt] = await holdResponses(
    (origin) => origin === space.endpoint,
    ["auto_memory", "search", "write_create_only"],
    async () => {
      await appendTurn(old, onWire, 2);
      return Promise.all([
        search(app, old, spoken),
        write(app, old, "FLIGHT", target),
        space.writer.flush(),
      ]);
    },
    async () => {
      await appendTurn(queuedSession, alreadyQueued);
      report.beforeClose = queue(space, alreadyQueued);
      assert.equal(report.beforeClose.length, 1);
      await toggle(app, false);
    },
  );
  assert(found.includes(spoken) && !found.includes(shared), found);
  assert(JSON.parse(written).indexed && JSON.parse(written).verified, written);
  assert(receipt.ok, receipt.error);
  assert(read(join(space.dataDir, "memory", target)).includes("FLIGHT"));
  assert(
    !existsSync(join(app.registry.get("default").dataDir, "memory", target)),
  );
  const sent = audit.calls
    .slice(before)
    .filter((call) => call.job !== "health_check");
  assert.deepEqual(sent.map((call) => call.job).sort(), [
    "auto_memory",
    "load",
    "search",
    "write_create_only",
  ]);
  assert(
    sent.every(
      (call) =>
        call.endpoint === space.endpoint && call.correctToken && call.success,
    ),
  );
  assert.deepEqual(queue(space), report.beforeClose);
  report.inFlight = sent;
}

async function unconfigured(app, create, primary) {
  const session = create("no-model");
  await state(app, session, primary, "model_unconfigured");
  await appendTurn(session, "STENOAUTOUNCONFIGURED");
  assert.equal((await primary.writer.flush()).ok, false);
  await state(app, session, primary, "model_unconfigured", 1);
  assert(
    audit.calls.some(
      (item) => item.job === "auto_memory" && item.status === 503,
    ),
  );
  assert.equal(models.stats.completions, 0);
  assert.equal(batches(primary).length, 1);
}

async function lifecycle(app, create, primary) {
  assert.equal(app.registry.list().length, 1);
  assert((await primary.writer.flush()).ok);
  const first = create("initial");
  const start = await state(app, first, primary, "running");
  assert.equal(start.directory, directory);
  assert.equal(start.independentEnabled, false);
  assert(JSON.parse(await write(app, first, shared)).indexed);
  const invalid = await app.workspaces.validateWorkspace({
    directory: join(root, "missing"),
  });
  assert(!invalid.ok && invalid.error.code && invalid.error.message);
  report.validation = invalid.error;
  assert(!existsSync(join(root, "missing")));

  phase("D: first enable, fresh library, independent automatic switch");
  const id = await holdResponses(
    (origin) => origin !== primary.endpoint,
    ["health_check"],
    () => toggle(app, true),
    async () => {
      const snapshot = await app.workspaces.overview({ sessionId: first.id });
      const starting = snapshot.spaces.find((space) => space.id !== primary.id);
      report.coldStart = starting.spaceStatus;
      assert.equal(report.coldStart, "starting");
      assert.equal(snapshot.activeSessionSpace.id, primary.id);
      assert((await search(app, first, shared)).includes(shared));
    },
  );
  assert.notEqual(id, primary.id);
  const space = app.registry.get(id);
  report.primary = identity(primary);
  report.independent = identity(space);
  for (const key of Object.keys(report.primary))
    assert.notEqual(report.primary[key], report.independent[key]);
  assert(!existsSync(join(space.dataDir, "memory", path)));
  const old = create("independent");
  const later = create("pending");
  await active(app, old, space);
  await active(app, later, space);
  await active(app, first, primary);
  assert(JSON.parse(await write(app, old, spoken)).indexed);
  const browse = await app.panel.load({ space: primary.id, path });
  assert(
    browse.ok &&
      browse.content.includes(shared) &&
      !browse.content.includes(spoken),
  );
  await active(app, old, space);
  workspace.title = "Renamed project";
  const renamed = await state(app, old, space, "running");
  assert.equal(renamed.name, workspace.title);
  assert.equal(renamed.spaceId, id);
  assert.equal(renamed.key, start.key);
  assert.equal(app.registry.list().length, 2);
  assert.deepEqual(identity(app.registry.get(id)), report.independent);
  for (const enabled of [false, true]) {
    const result = await app.workspaces.setAutoMemory({ spaceId: id, enabled });
    assert(result.ok && result.enabled === enabled);
    const row = await state(app, old, space, enabled ? "running" : "disabled");
    assert.equal(row.independentEnabled, true);
    if (!enabled) {
      await appendTurn(old, "STENOAUTODISABLED");
      assert.equal(batches(space).length, 0);
      await state(app, old, primary, "running");
    }
  }

  phase("D: switch with three outstanding real HTTP jobs");
  await switchInFlight(app, old, app.registry.get(id), create("queued-early"));
  await active(app, old, space);
  const next = create("after-close");
  await active(app, next, primary);
  const row = await state(app, old, space, "paused_by_switch", 1);
  assert.equal(row.independentEnabled, false);
  const before = audit.calls.length;
  await appendTurn(later, pending);
  assert((await app.registry.get(id).writer.flush()).paused);
  await state(app, later, space, "paused_by_switch", 2);
  assert(!audit.calls.slice(before).some((call) => call.job === "auto_memory"));
  report.queue = queue(space);
  assert.equal(report.queue.length, 2);
  await appendTurn(next, after);
  assert((await app.registry.get("default").writer.flush()).ok);
  assert((await search(app, next, shared)).includes(shared));
  assert((await search(app, old, spoken)).includes(spoken));
  assert.deepEqual(queue(space), report.queue);
  saved.session = later.header;
  saved.defaultSession = next.header;
  rows.length = 0; // Host removal is not authorization to remove disk data.
  await state(app, later, space, "paused_by_switch", 2);
  assert(read(join(space.dataDir, "memory", path)).includes(spoken));
  assert.deepEqual(queue(space), report.queue);
}

async function restore(app, create, primary) {
  const { id } = report.independent;
  let space = app.registry.get(id);
  assert.deepEqual(identity(primary), report.primary);
  assert.deepEqual(identity(space), report.independent);
  assert.deepEqual(queue(space), report.queue);
  const old = create(saved.session.id, saved.session.createdAt);
  const existing = create(
    saved.defaultSession.id,
    saved.defaultSession.createdAt,
  );
  await active(app, old, space);
  await active(app, existing, primary);
  await state(app, old, space, "paused_by_switch", 2);
  assert.equal(await toggle(app, true, true), id);
  space = app.registry.get(id);
  assert.deepEqual(identity(space), report.independent);
  assert((await space.writer.flush()).ok);
  await state(app, old, space, "running");
  assert.equal(queue(space).length, 0);
  await active(app, existing, primary);
  const fresh = create("after-reopen");
  await active(app, fresh, space);
  const restored = await search(app, fresh, spoken);
  assert(restored.includes(spoken) && !restored.includes(shared));
  const trace = audit.calls.at(-1).trace;
  assert(
    trace.embedding_active && trace.vector_hits > 0 && trace.r4_reranker_active,
  );
  report.restoredSearch = trace;
  const deliveries = audit.calls.filter(
    (call) => call.job === "auto_memory" && call.success,
  );
  for (const [marker, owner] of [
    ["STENOAUTOUNCONFIGURED", primary],
    [onWire, space],
    [alreadyQueued, space],
    [pending, space],
    [after, primary],
  ]) {
    const delivered = deliveries.filter((call) => call.marker === marker);
    assert.equal(delivered.length, 1, marker);
    const [call] = delivered;
    assert(call.modified && call.correctToken && call.queuedBeforeSend);
    assert.equal(call.endpoint, owner.endpoint);
    assert(read(join(owner.dataDir, "memory", call.daily)).includes(marker));
  }
  assert.equal(deliveries.length, 5);
  report.deliveries = deliveries;
}

audit.install();
try {
  report.wheel = verifyWheel(
    env,
    join(pkg, "vendor/wheels/reme_ai-0.4.3-py3-none-any.whl"),
    root,
  );
  phase("D: no configured LLM returns 503 and retains the turn");
  const noModel = { ...env };
  for (const name of Object.keys(noModel))
    if (/^(LLM|OPENAI)_/.test(name)) delete noModel[name];
  await managed(noModel, unconfigured);
  phase("D: restart with loopback model, default queue recovery");
  await managed(env, lifecycle);
  rows.push(workspace);
  phase(
    "D: cold restart while paused, reopen, replay once to the same instance",
  );
  await managed(env, restore);
  assert.deepEqual(models.stats.errors, []);
  assert.equal(report.launches.length, report.stopped.length);
  report.passed = true;
} finally {
  audit.restore();
  for (const child of audit.children) child.stdin.end();
  await Promise.all([...audit.children].map((child) => once(child, "exit")));
  await models.close();
  report.remainingChildren = audit.children.size;
  phase(report.passed ? "passed" : "failed: " + report.phase);
}
