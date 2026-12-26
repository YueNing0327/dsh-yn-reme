// Run from integrations/dsh after npm ci:
// node tests/real-spaces.mjs NEW_OUTPUT_DIR PYTHON SNAPSHOT_ROOT [INSTALLED_PACKAGE]
// SNAPSHOT_ROOT contains isolated <id>/memory/{daily,digest} copies. Never use
// a live directory. The runner only reads these copies; it does not adopt
// existing processes, credentials, routes, model providers or DSH profiles.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { once } from "node:events";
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
  workerIdentity,
} from "./real-spaces-host.mjs";
import { isolatedEnvironment, localModels } from "./real-spaces-models.mjs";

const [output, interpreter, snapshot, installed] = process.argv.slice(2);
assert(
  output && interpreter && snapshot,
  "Expected NEW_OUTPUT_DIR PYTHON SNAPSHOT_ROOT [INSTALLED_PACKAGE]",
);
const root = resolve(output);
mkdirSync(root, { mode: 0o700 });
const pkg = installed
  ? resolve(installed)
  : fileURLToPath(new URL("..", import.meta.url));
const fromPackage = (file) => import(pathToFileURL(join(pkg, file)).href);
const suite = await fromPackage("index.mjs");
const { startBackend } = await fromPackage(
  "plugins/dsh-steno-plugin/package/lib/backend.mjs",
);
const { version } = JSON.parse(read(join(pkg, "package.json")));
const models = await localModels();
const env = isolatedEnvironment(root, resolve(interpreter), models.base);
const audit = auditTraffic(root, env);
const report = {
  started: new Date().toISOString(),
  package: pkg,
  version,
  models: {
    provider: "deterministic loopback (1024-d feature hashing + daily_write)",
    ...models,
  },
  launches: audit.launches,
};
const save = (file, data) =>
  writeFileSync(file, JSON.stringify(data, null, 2) + "\n");
const checkpoint = (phase) => {
  console.log(phase);
  report.phase = phase;
  audit.setPhase(phase);
  save(join(root, "results.json"), report);
};
const marker = (space) => sha(space.id).slice(0, 14);
const note = (space) => "STENONOTE" + marker(space);
const hot = (space) => "STENOHOT" + marker(space);
const fact = (space) => "STENOPUBLIC" + marker(space);
const who = (space) => "STENOPERSONA" + marker(space);
const automatic = (space, label) => "STENOAUTO" + marker(space) + label;
const path = "digest/shared-name.md";
const uniquePath = (space) => "digest/only-" + marker(space) + ".md";
const exec = (app, session, name, args) =>
  app.tools.get(app.tools.get("reme_search") ? name.replace(/^steno_/, "reme_") : name).execute(args, {
    agent: { session },
    signal: new AbortController().signal,
  });

function directory(...parts) {
  const dir = join(...parts);
  mkdirSync(dir, { recursive: true });
  return dir;
}

function hotFixture(space) {
  save(join(space.hotDir, "public.json"), [{ id: "P1", fact: fact(space) }]);
  save(join(space.hotDir, "persona.json"), [
    {
      id: "U1",
      priority: 1,
      who: who(space),
      role: "example",
      taboo: "private",
      focus: "isolation",
    },
  ]);
  save(join(space.hotDir, "rules.json"), [
    {
      id: "R1",
      priority: 1,
      scene: "test",
      constraint: hot(space),
      anchor: "verified",
    },
  ]);
}

function checkLayout(spaces) {
  const result = [];
  for (const space of spaces) {
    assert(!space.fault, space.fault);
    assert.match(space.endpoint, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert(space.requestTimeoutMs >= 30000);
    assert(token(space).length >= 32);
    assert.equal(
      space.tokenFile,
      join(space.dataDir, "control", "instance-token"),
    );
    assert.equal(space.hotDir, join(space.dataDir, "hot"));
    for (const dir of [
      "queue",
      "memory/daily",
      "memory/digest",
      "memory/metadata",
    ]) {
      assert(statSync(join(space.dataDir, dir)).isDirectory());
    }
    for (const pool of ["rules", "persona", "public"]) {
      JSON.parse(read(join(space.hotDir, pool + ".json")));
    }
    assert.deepEqual(space.sharedReadSpaces, []);
    assert(!existsSync(join(space.dataDir, ".venv")));
    const worker = workerIdentity(space.dataDir);
    assert.equal(worker.port, Number(new URL(space.endpoint).port));
    assert.equal(worker.python, env.STENO_PYTHON);
    assert.equal(resolve(worker.workspace), join(space.dataDir, "memory"));
    assert.equal(worker.dream, space.autoDreamEnabled);
    assert.equal(worker.cron, space.dreamCron);
    assert.equal(worker.index, true);
    result.push({
      id: space.id,
      name: space.name,
      endpoint: space.endpoint,
      dataDir: space.dataDir,
      workspaceDirs: space.workspaceDirs,
      hotDir: space.hotDir,
      tokenSHA256: sha(token(space)),
      tokenLength: token(space).length,
      autoMemoryEnabled: space.autoMemoryEnabled,
      autoMemoryInterval: space.autoMemoryInterval,
      autoDreamEnabled: space.autoDreamEnabled,
      dreamCron: space.dreamCron,
      managed: space.managed,
      requestTimeoutMs: space.requestTimeoutMs,
    });
  }
  for (const key of ["dataDir", "endpoint", "hotDir", "tokenSHA256"]) {
    assert.equal(
      new Set(result.map((item) => item[key])).size,
      result.length,
      key,
    );
  }
  return result;
}

function assertOwn(value, space, all, field, tag) {
  assert(value?.includes(field(space)), space.id + ": missing " + tag);
  for (const peer of all) {
    if (peer.id !== space.id)
      assert(!value.includes(field(peer)), space.id + ": foreign " + tag);
  }
}

function transactions(start, space) {
  const calls = audit.calls.slice(start);
  for (const call of calls) {
    assert.equal(call.endpoint, space.endpoint);
    assert.equal(call.correctToken, true);
    assert.equal(call.status, 200);
    assert.equal(call.success, true);
  }
  return calls;
}

async function writeNotes(app, space, session, target) {
  const start = audit.calls.length;
  const notes = [[target, note(space) + " " + target]];
  if (!existsSync(join(space.dataDir, "memory", uniquePath(space)))) {
    notes.push([uniquePath(space), "Only " + marker(space)]);
  }
  for (const [file, content] of notes) {
    const result = await exec(app, session, "steno_write", {
      path: file,
      name: "Common",
      description: "Local verification",
      content,
    });
    const receipt = JSON.parse(result);
    assert(receipt.indexed && receipt.verified && receipt.created, space.id + ": write not indexed or verified");
    assert(read(join(space.dataDir, "memory", file)).includes(content));
  }
  const calls = transactions(start, space);
  assert.equal(
    calls.filter((c) => c.job === "write_create_only").length,
    notes.length,
  );
  return sha(readFileSync(join(space.dataDir, "memory", target)));
}

async function verifyTools(app, space, session, target = path) {
  const spaces = app.registry.list();
  const start = audit.calls.length;
  const tools = [
    ["steno_search", { query: note(space) }],
    [
      "steno_search",
      { query: note(space), queries: ["Common", "Local verification"] },
    ],
    ["steno_find", { keyword: "STENONOTE", path: "digest" }],
    ["steno_list", { path: "digest", limit: 500 }],
    ["steno_load", { path: target }],
    ["steno_hot", {}],
  ];
  assert.equal(Boolean(app.tools.get("reme_search")), !app.tools.get("steno_search"));
  for (const [name, args] of tools) {
    const result = await exec(app, session, name, args);
    assertOwn(
      result,
      space,
      spaces,
      name === "steno_list" ? uniquePath : name === "steno_hot" ? hot : note,
      name,
    );
    if (name === "steno_list" || name === "steno_find")
      assert(result.includes(target));
    if (name === "steno_hot") {
      assertOwn(result, space, spaces, fact, "public");
      assertOwn(result, space, spaces, who, "persona");
    }
  }
  const calls = transactions(start, space);
  const search = calls.filter((c) => c.job === "search").map((c) => c.trace);
  assert.deepEqual(
    search.slice(0, 2).map((t) => t.query_count),
    [1, 3],
  );
  for (const trace of search) {
    assert.equal(trace.engine, "steno_v3");
    assert(
      trace.embedding_active &&
        trace.vector_hits > 0 &&
        trace.r4_reranker_active,
    );
  }
  const section = (
    await app.prompts.assemble({ session, agent: { session } })
  ).sections.find((s) => s.name === "steno-hot-layer");
  for (const field of [hot, fact, who])
    assertOwn(section.text, space, spaces, field, "system prompt");
  return {
    id: space.id,
    verified: tools.map(([name]) => app.tools.get("reme_search") ? name.replace(/^steno_/, "reme_") : name),
    search,
    hotPrompt: true,
  };
}

async function verifyPanel(app, space, target = path) {
  const spaces = app.registry.list();
  const start = audit.calls.length;
  const rpc = app.panel;
  const choices = await rpc.spaces();
  assert(choices.ok && choices.enabled);
  assert.deepEqual(
    choices.spaces.map((item) => item.label),
    spaces.map((s) => s.name),
  );
  const input = { space: space.id, path: target, query: note(space) };
  const list = await rpc.list(input);
  const load = await rpc.load(input);
  const search = await rpc.search(input);
  const pools = await rpc.hot(input);
  const diagnostics = await rpc.diagnostics(input);
  for (const response of [list, load, search, pools, diagnostics])
    assert(response.ok, space.id + " RPC");
  assertOwn(list.files.join("\n"), space, spaces, uniquePath, "panel list");
  assertOwn(load.content, space, spaces, note, "panel load");
  assertOwn(search.answer, space, spaces, note, "panel search");
  assertOwn(JSON.stringify(pools.rules), space, spaces, hot, "panel hot");
  assertOwn(JSON.stringify(pools.public), space, spaces, fact, "panel public");
  assertOwn(JSON.stringify(pools.persona), space, spaces, who, "panel persona");
  const health = diagnostics.health.metadata.health;
  assert(
    health.healthy &&
      health.components.file_store.default.n_chunks_with_embedding > 0,
  );
  const jobs = transactions(start, space).map((c) => c.job);
  assert.deepEqual([...new Set(jobs)].sort(), [
    "health_check",
    "list",
    "load",
    "search",
    "status",
  ]);
  return {
    id: space.id,
    choices: choices.spaces.map((s) => s.label),
    jobs,
    hot: true,
    health,
  };
}

async function memory(app, space, label, expected) {
  const cwd = space.workspaceDirs[0] || directory(root, "project");
  const session = app.session(label + space.id, cwd);
  const stamp = automatic(space, label);
  const before = audit.calls.length;
  const { writer } = space;
  const rounds = expected ? space.autoMemoryInterval : 1;
  for (let turn = 1; turn <= rounds; turn++) {
    await appendTurn(session, stamp, turn);
    if (expected && turn < rounds) {
      assert.equal(batches(space).length, 1);
      assert.equal(writer.status().queuedTurns, turn);
      assert(!audit.calls.slice(before).some((c) => c.job === "auto_memory"));
    }
  }
  const result = await writer.flush();
  assert(result.ok, result.error);
  const deliveries = transactions(before, space).filter(
    (c) => c.job === "auto_memory",
  );
  assert.equal(deliveries.length, Number(expected));
  assert.equal(batches(space).length, 0);
  const delivery = deliveries[0];
  if (expected) {
    assert(
      delivery.queuedBeforeSend && delivery.modified && delivery.tagged === 1,
    );
    assert.equal(delivery.marker, stamp);
    assert.equal(delivery.messages, 2 * rounds);
    assert(read(join(space.dataDir, "memory", delivery.daily)).includes(stamp));
    assert(
      (
        await exec(app, session, "steno_load", { path: delivery.daily })
      ).includes(stamp),
    );
  }
  for (const peer of app.registry.list()) {
    const dialog = join(peer.dataDir, "memory", "session", "dialog");
    const found =
      existsSync(dialog) &&
      readdirSync(dialog).some((file) =>
        read(join(dialog, file)).includes(stamp),
      );
    assert.equal(found, expected && peer === space);
  }
  return {
    id: space.id,
    expected,
    requests: deliveries.length,
    delivery,
    queueAfter: 0,
  };
}

async function sharing(app, sessions, primary, second) {
  const readSpace = primary.id;
  const start = audit.calls.length;
  const [first, other] = app.registry.list();
  const denied = await exec(app, sessions[1], "steno_load", { path, readSpace }).catch(error => error.message);
  assert(denied.includes("denied"));
  const forged = {
    id: sessions[1].id,
    header: { ...sessions[1].header, cwd: primary.workspaceDirs[0] },
  };
  const rejected = await exec(app, forged, "steno_load", { path }).catch(error => error.message);
  assert(rejected.includes("Unregistered"));
  assert.equal(audit.calls.length, start);
  await app.update([primary, { ...second, sharedReadSpaces: [readSpace] }]);
  const result = await exec(app, sessions[1], "steno_load", {
    path,
    readSpace,
  });
  assertOwn(result, first, [first, other], note, "explicit shared read");
  const own = await exec(app, sessions[1], "steno_load", { path });
  assertOwn(own, other, [first, other], note, "own read after sharing");
  const afterReads = audit.calls.length;
  const deniedWrite = await exec(app, sessions[1], "steno_write", {
    path: "digest/foreign.md",
    name: "n",
    description: "d",
    content: "no",
    readSpace,
  }).catch((error) => error.message);
  assert(/readSpace|denied/.test(deniedWrite));
  assert.equal(audit.calls.length, afterReads);
  assert(!existsSync(join(first.dataDir, "memory", "digest", "foreign.md")));
  return {
    denied,
    forged: rejected,
    explicitRead: true,
    ownerUnchanged: true,
    foreignWrites: 0,
  };
}

async function failureTest(app, space, session, label) {
  const status = { id: space.id };
  if (space.managed)
    status.stopped = await assertStopped({ ...space, pid: space.backend.pid });
  const before = audit.calls.length;
  const errors = {};
  for (const [name, args] of [
    ["steno_search", { query: "unavailable" }],
    [
      "steno_write",
      {
        path: "digest/forbidden.md",
        name: "tmp",
        description: "test",
        content: "No write",
      },
    ],
    ["steno_find", { keyword: "STENONOTE" }],
    ["steno_load", { path }],
    ["steno_list", { path: "digest" }],
    ["steno_hot", {}],
  ]) {
    await assert.rejects(exec(app, session, name, args), error => {
      errors[name] = error.message;
      return error.message.includes(space.id) && /fail|error|unavailable|not running|401/i.test(error.message);
    });
  }
  if (space.sharedReadSpaces.length) {
    await assert.rejects(exec(app, session, "steno_load", {
      path,
      readSpace: space.sharedReadSpaces[0],
    }), error => {
      errors.authorizedRead = error.message;
      return error.message.includes(space.id);
    });
  }
  const assembled = await app.prompts.assemble({ session, agent: { session } });
  assert.equal(
    assembled.sections.find((s) => s.name === "steno-hot-layer").text,
    "",
  );
  await appendTurn(session, automatic(space, label));
  const receipt = await space.writer.flush();
  assert(!receipt.ok && receipt.error.includes(space.id));
  const { autoMemoryState, pendingCount, lastError } = space.writer.status();
  assert.equal(autoMemoryState, "delivery_failed");
  assert.equal(pendingCount, 1);
  assert(lastError && !lastError.includes(token(space)));
  status.autoMemoryState = autoMemoryState;
  const snapshot = await app.workspaces.overview({ sessionId: session.id });
  const row = snapshot.spaces.find((item) => item.id === space.id);
  assert.equal(row.autoMemoryState, autoMemoryState);
  assert.equal(row.pendingCount, pendingCount);
  if (space.managed) assert.equal(row.spaceStatus, "offline");
  errors.auto_memory = receipt.error;
  assert.equal(batches(space).length, 1);
  const panel = await app.panel.hot({ space: space.id });
  assert(!panel.ok && panel.error.includes(space.id));
  for (const item of app.registry.list()) {
    assert(!existsSync(join(item.dataDir, "memory", "digest", "forbidden.md")));
  }
  const requests = audit.calls.slice(before);
  const crossed = requests.filter((c) => c.endpoint !== space.endpoint).length;
  assert.equal(crossed, 0);
  if (label === "auth")
    assert(requests.length >= 7 && requests.every((c) => c.status === 401));
  return {
    ...status,
    errors,
    queued: 1,
    panel: panel.error,
    requests: requests.length,
    defaultRequests: crossed,
    emptyPrompt: true,
  };
}

async function replay(app, id, label, start) {
  const space = app.registry.get(id);
  const result = await space.writer.flush();
  assert(result.ok, result.error);
  const sent = audit.calls.slice(start).filter((c) => c.job === "auto_memory");
  assert.equal(sent.length, 1);
  const [record] = sent;
  assert.equal(record.endpoint, space.endpoint);
  assert.equal(record.marker, automatic(space, label));
  assert(record.queuedBeforeSend && record.modified && record.status === 200);
  assert(
    read(join(space.dataDir, "memory", record.daily)).includes(record.marker),
  );
  assert.equal(batches(space).length, 0);
  return record;
}

async function settingsCheck(app, rows, sessions) {
  const expected = rows.map((row) => app.registry.get(row.id));
  const missing = join(root, "mistyped-project");
  const broken = [
    { id: "missing", workspaceDirs: [missing] },
    {
      id: "duplicate",
      workspaceDirs: [directory(root, "duplicate"), rows[1].workspaceDirs[0]],
    },
    {
      id: "damaged",
      workspaceDirs: [directory(root, "damaged")],
      dreamCron: "not a schedule",
    },
    {
      id: "conflict",
      workspaceDirs: [directory(root, "conflict")],
      endpoint: expected[0].endpoint,
    },
  ];
  const launches = audit.launches.length;
  const report = { healthy: {}, blocked: 0, fallbackRequests: 0 };
  async function verify(label, owners) {
    let passed = 0;
    for (const [i, session] of owners.entries()) {
      const space = expected[i];
      const start = audit.calls.length;
      const result = await exec(app, session, "steno_search", {
        query: note(space),
      });
      assertOwn(result, space, expected, note, label);
      const calls = transactions(start, space);
      assert.equal(calls.filter((call) => call.job === "search").length, 1);
      passed++;
    }
    report.healthy[label] = passed;
  }
  async function reject(label, row) {
    const start = audit.calls.length;
    const session = app.session(label, row.workspaceDirs[0]);
    await assert.rejects(exec(app, session, "steno_search", { query: "bad" }), Error);
    await assert.rejects(exec(app, session, "steno_write", {
      path: "digest/forbidden-settings.md",
      name: "No",
      description: "Blocked",
      content: "No write",
    }), Error);
    report.fallbackRequests += audit.calls.length - start;
    assert.equal(report.fallbackRequests, 0);
    report.blocked += 2;
  }
  const fresh = (label) =>
    rows.map((row) => app.session(label + "-" + row.id, row.workspaceDirs[0]));

  // Original settings-check.log *replaced* project-b's directory. Keep the
  // last valid assignment, mark the typo, and reject the bogus target.
  await verify("before", sessions);
  await app.update([rows[0], { ...rows[1], workspaceDirs: [missing] }]);
  const rejected = await app.workspaces.overview({ sessionId: sessions[1].id });
  assert.equal(rejected.activeSessionSpace.id, rows[1].id);
  const typo = rejected.workspaces.find((item) => item.directory === missing);
  assert(typo.validationError?.message);
  report.rejected = typo.validationError.code;
  assert.equal(report.rejected, "INVALID_WORKSPACE");
  await verify("rejectedEdit", sessions);
  await verify("rejectedEditNew", fresh("edit"));
  await reject("bad-edit", broken[0]);

  // Invalid extra rows must not revoke unrelated live tools or claim their
  // directories, even if they precede a valid row in the incoming settings.
  const update = app.update([...broken, ...rows]);
  await Promise.all([update, verify("duringUpdate", sessions)]);
  await verify("fourInvalid", sessions);
  await verify("fourInvalidNew", fresh("invalid"));
  const snapshot = await app.workspaces.overview({ sessionId: sessions[1].id });
  assert(snapshot.ok);
  const invalid = snapshot.spaces.filter(
    (space) => space.spaceStatus === "invalid_config",
  );
  assert.equal(invalid.length, broken.length);
  report.invalidRows = invalid.map((space) => {
    assert(space.validationError?.code && space.validationError.message);
    return { id: space.id, error: space.validationError.code };
  });
  assert.deepEqual(
    Object.fromEntries(report.invalidRows.map((row) => [row.id, row.error])),
    {
      missing: "INVALID_WORKSPACE",
      duplicate: "DUPLICATE_WORKSPACE",
      conflict: "DUPLICATE_PORT",
      damaged: "INVALID_SPACE",
    },
  );
  for (const row of broken) await reject("bad-" + row.id, row);
  assert.equal(audit.launches.length, launches);
  await app.update(rows);
  await verify("restored", sessions);
  assert(!existsSync(missing));
  return report;
}

async function managed() {
  const a = (report.A = {});
  const b = (report.B = {});
  const primary = {
    id: "default",
    name: "主空间",
    workspaceDirs: [directory(root, "project")],
    autoMemoryEnabled: true,
    autoMemoryInterval: 1,
  };
  const second = {
    id: "project-b",
    name: "项目空间 B",
    workspaceDirs: [directory(root, "project-b")],
    autoMemoryEnabled: false,
    autoMemoryInterval: 1,
    autoDreamEnabled: true,
    dreamCron: "13 2 29 2 *",
  };
  checkpoint("A: empty install");
  assert(!existsSync(env.STENO_WORKSPACE_DIR));
  let app = await host(suite, env, audit);
  let spaces;
  try {
    assert(!app.tools.get("reme_search"));
    assert.equal(app.registry.list().length, 1);
    const first = app.registry.get("default");
    a.layout = checkLayout([first]);
    assert(
      first.managed &&
        first.autoMemoryEnabled &&
        first.autoMemoryInterval === 5,
    );
    assert(!existsSync(join(env.STENO_WORKSPACE_DIR, "router.cjs")));
    a.unauthenticated = await audit.credentialProbe(first);
    hotFixture(first);
    const session = app.session("first", primary.workspaceDirs[0]);
    const early = "digest/first.md";
    a.createdSHA256 = await writeNotes(app, first, session, early);
    a.tools = await verifyTools(app, first, session, early);
    a.panel = await verifyPanel(app, first, early);
    a.memory = await memory(app, first, "fresh", true);
    a.passed = true;
    checkpoint("B: live settings + same file name");
    await app.update([primary, second]);
    spaces = app.registry.list();
    assert.equal(spaces.length, 2);
    assert.equal(spaces[0].endpoint, first.endpoint);
    assert.equal(spaces[0].name, primary.name);
    b.layout = checkLayout(spaces);
    hotFixture(spaces[1]);
    const sessions = spaces.map((s) =>
      app.session("dual-" + s.id, directory(s.workspaceDirs[0], "sub")),
    );
    b.sha256 = [];
    b.tools = [];
    b.panel = [];
    for (const [i, s] of spaces.entries())
      b.sha256.push(await writeNotes(app, s, sessions[i], path));
    assert.notEqual(b.sha256[0], b.sha256[1]);
    for (const [i, s] of spaces.entries()) {
      b.tools.push(await verifyTools(app, s, sessions[i]));
      b.panel.push(await verifyPanel(app, s));
    }
    b.memory = [
      await memory(app, spaces[0], "first", true),
      await memory(app, spaces[1], "first", false),
    ];
    checkpoint("B: settings-check replacement + four invalid rows");
    b.settingsCheck = await settingsCheck(app, [primary, second], sessions);
    checkpoint("B: reversed memory switches");
    primary.autoMemoryEnabled = false;
    second.autoMemoryEnabled = true;
    await app.update([primary, second]);
    spaces = app.registry.list();
    b.memory.push(
      await memory(app, spaces[0], "reverse", false),
      await memory(app, spaces[1], "reverse", true),
    );
    b.beforeRestart = checkLayout(spaces);
  } finally {
    await app.dispose();
  }
  b.stopped = await Promise.all(
    spaces.map((s) => assertStopped({ ...s, pid: s.backend.pid })),
  );
  checkpoint("B: restored settings, data and ports");
  app = await host(suite, env, audit, {
    spaces: [primary, second],
    enableLegacyRemeAlias: true,
  });
  try {
    assert(app.tools.get("reme_search") && !app.tools.get("steno_search"));
    spaces = app.registry.list();
    b.restored = checkLayout(spaces);
    assert.deepEqual(b.restored, b.beforeRestart);
    const sessions = spaces.map((s) =>
      app.session("restored-" + s.id, s.workspaceDirs[0]),
    );
    b.recheck = [];
    for (const [i, s] of spaces.entries()) {
      assert.equal(
        sha(readFileSync(join(s.dataDir, "memory", path))),
        b.sha256[i],
      );
      b.recheck.push(await verifyTools(app, s, sessions[i]));
    }
    b.sharing = await sharing(app, sessions, primary, second);
    spaces = app.registry.list();
    checkpoint("B: bound backend stopped");
    await spaces[1].backend.dispose();
    b.fault = await failureTest(app, spaces[1], sessions[1], "failure");
    await spaces[0].check();
  } finally {
    await app.dispose();
  }
  b.finalStop = await assertStopped({
    ...spaces[0],
    pid: spaces[0].backend.pid,
  });
  checkpoint("B: pending turn delivered once after recovery");
  const before = audit.calls.length;
  app = await host(suite, env, audit, { spaces: [primary, second] });
  try {
    spaces = app.registry.list();
    b.replayed = await replay(app, second.id, "failure", before);
  } finally {
    await app.dispose();
  }
  b.recoveredStop = await Promise.all(
    spaces.map((s) => assertStopped({ ...s, pid: s.backend.pid })),
  );
  b.passed = true;
}

// Hash relative paths as well as content. The evidence never includes an
// existing note's name or text. Preserve timestamps for in-place comparisons.
function inventory(base, copyRoot) {
  const entries = {};
  function walk(dir) {
    for (const item of readdirSync(dir, { withFileTypes: true }).sort((a, b) =>
      a.name.localeCompare(b.name),
    )) {
      const file = join(dir, item.name);
      const rel = relative(base, file);
      const key = sha(rel.split(sep).join("/"));
      const dest = copyRoot && join(copyRoot, rel);
      assert(
        item.isDirectory() || item.isFile(),
        "Unexpected link in offline snapshot",
      );
      if (item.isDirectory()) {
        entries[key] = { directory: true };
        if (dest) directory(dest);
        walk(file);
      } else {
        const bytes = readFileSync(file);
        entries[key] = {
          hash: sha(bytes),
          modifiedNs: String(statSync(file, { bigint: true }).mtimeNs),
          note: item.name.endsWith(".md"),
        };
        if (dest) {
          assert(
            item.name.endsWith(".md"),
            "Snapshots must contain Markdown only",
          );
          assert(!existsSync(dest));
          copyFileSync(file, dest);
        }
      }
    }
  }
  walk(base);
  return entries;
}

function useSnapshot(id, index, folder) {
  const dataDir = directory(folder, id);
  const memoryDir = directory(dataDir, "memory");
  const source = join(resolve(snapshot), id, "memory");
  const files = inventory(source, memoryDir);
  assert(Object.values(files).some((entry) => entry.note));
  directory(memoryDir, "daily");
  directory(memoryDir, "digest");
  directory(dataDir, "queue");
  const tokenFile = join(directory(dataDir, "control"), "instance-token");
  writeFileSync(tokenFile, randomBytes(32).toString("hex"), {
    mode: 0o600,
    flag: "wx",
  });
  const hotDir = directory(dataDir, "hot");

  hotFixture({ id, hotDir });
  return {
    id,
    name: "Archive " + id,
    dataDir,
    tokenFile,
    hotDir,
    managed: false,
    // Offline plan only. clone allocates unrelated ephemeral listeners.
    endpoint: "http://127.0.0.1:" + (23001 + index),
    workspaceDirs: [directory(root, "workspaces", id)],
    autoMemoryEnabled: true,
    autoMemoryInterval: 1,
    autoDreamEnabled: false,
  };
}

function compareCopied(source, clone, includeTime) {
  let notes = 0,
    files = 0;
  for (const [key, item] of Object.entries(source)) {
    const saved = clone[key];
    assert(
      saved && saved.hash === item.hash && saved.directory === item.directory,
      "Missing or changed item " + key,
    );
    if (includeTime)
      assert.equal(saved.modifiedNs, item.modifiedNs, "Rewritten item " + key);
    if (item.note) notes++;
    if (!item.directory) files++;
  }
  return { notes, files, identical: true, checkedModifiedTime: includeTime };
}

async function migration() {
  checkpoint("C: audit snapshots, migrate + restore, then clone");
  const c = (report.C = {
    credentials: [],
    tools: [],
    panel: [],
    memory: [],
    sha256: {},
  });
  const base = directory(root, "migration");
  const legacy = directory(base, "legacy");
  const clone = join(base, "staging");
  const config = join(base, "options.json");
  const plan = join(base, "plan.json");
  const receipt = join(base, "receipt.json");
  const applied = join(base, "applied.json");
  const ids = ["space-1", "space-2", "space-3", "space-4", "space-5"];
  const originals = ids.map((id, i) => useSnapshot(id, i, legacy));
  const run = (...args) =>
    JSON.parse(
      execFileSync(
        process.execPath,
        [join(pkg, "scripts/migrate-spaces.mjs"), ...args],
        {
          cwd: base,
          env,
          encoding: "utf8",
          windowsHide: true,
        },
      ),
    );
  save(config, { routerFile: "./router.cjs", language: "zh" });
  save(plan, { spaces: originals });
  const before = inventory(legacy);
  const oldConfig = sha(readFileSync(config));
  save(join(base, "original.json"), before);
  c.apply = run("apply", plan, config, applied);
  assert.deepEqual(
    JSON.parse(read(config)).spaces.map((s) => s.endpoint),
    originals.map((s) => s.endpoint),
  );
  c.applyRollback = run("rollback", applied);
  assert.equal(sha(readFileSync(config)), oldConfig);
  assert.deepEqual(before, inventory(legacy));
  c.clone = run("clone", plan, config, receipt, clone);
  const options = JSON.parse(read(config));
  const copy = inventory(clone);
  c.copied = compareCopied(before, copy, false);
  assert.equal(Object.keys(before).length, Object.keys(copy).length);
  save(join(base, "staged.json"), copy);
  const external = [];
  const isolated = isolatedEnvironment(base, env.STENO_PYTHON, models.base);
  try {
    checkpoint("C: start independent external services");
    for (const space of options.spaces) {
      assert.equal(space.managed, false);
      assert.equal(space.dataDir, join(clone, space.id));
      assert(
        new URL(space.endpoint).port > 1024 &&
          !originals.some((s) => s.endpoint === space.endpoint),
      );
    }
    const settled = await Promise.allSettled(
      options.spaces.map(async (space) => {
        const backend = await startBackend(
          { ...space, managed: true },
          {
            rootDir: isolated.STENO_WORKSPACE_DIR,
            homeDir: isolated.HOME,
            env: isolated,
            fetchImpl: audit.fetchImpl,
            spawnImpl: audit.spawnImpl,
          },
        );
        external.push({ ...space, backend, pid: backend.pid });
      }),
    );
    for (const state of settled)
      if (state.status === "rejected") throw state.reason;
    checkpoint("C: mount five, verify every route and every wrong credential");
    const launches = audit.launches.length;
    const app = await host(suite, isolated, audit, options);
    try {
      const spaces = app.registry.list();
      assert.deepEqual(
        spaces.map((s) => s.id),
        ids,
      );
      c.layout = checkLayout(spaces);
      assert.equal(audit.launches.length, launches);
      const sessions = spaces.map((s) =>
        app.session("owned-" + s.id, s.workspaceDirs[0]),
      );
      for (const [i, space] of spaces.entries()) {
        for (const other of spaces) {
          if (other !== space)
            c.credentials.push(await audit.credentialProbe(space, other));
        }
        c.sha256[space.id] = await writeNotes(app, space, sessions[i], path);
      }
      assert.equal(new Set(Object.values(c.sha256)).size, 5);
      for (const [i, space] of spaces.entries()) {
        c.tools.push(await verifyTools(app, space, sessions[i]));
        c.panel.push(await verifyPanel(app, space));
        c.memory.push(await memory(app, space, "migration", true));
      }
      assert.equal(c.credentials.length, 20);
      // Use a disposable override, never edit one of the original files.
      checkpoint(
        "C: wrong credential, no failover or replay to changed identity",
      );
      const selected = spaces[0];
      const override = join(selected.dataDir, "control", "temporary-token");
      writeFileSync(override, randomBytes(32).toString("hex"), {
        flag: "wx",
        mode: 0o600,
      });
      const candidate = [
        { ...options.spaces[0], tokenFile: override },
        ...options.spaces.slice(1),
      ];
      await app.update(candidate);
      c.auth = await failureTest(
        app,
        app.registry.get(selected.id),
        app.session("auth-fault", selected.workspaceDirs[0]),
        "auth",
      );
      writeFileSync(override, token(selected));
      const start = audit.calls.length;
      await app.update(candidate);
      // Correcting a token changes the queue binding. A previous user's batch
      // must not be silently replayed to the newly configured identity.
      const corrected = app.registry.get(selected.id);
      assert.equal(
        audit.calls.slice(start).filter((c) => c.job === "auto_memory").length,
        0,
      );
      assert.equal(batches(corrected).length, 1);
      assert(corrected.fault && /queue/.test(corrected.fault));
      c.changedIdentity = { retained: 1, replayed: 0, reason: corrected.fault };
    } finally {
      await app.dispose();
    }
    for (const item of external) item.backend.assertRunning();
    c.externalPreserved = external.length;
  } finally {
    await Promise.all(external.map((item) => item.backend.dispose()));
    c.stopped = await Promise.all(external.map(assertStopped));
    audit.setPhase("C: verify originals and roll back");
    c.rollback = run("rollback", receipt);
  }
  const stagedAfter = inventory(clone);
  c.afterExercise = compareCopied(copy, stagedAfter, true);
  const after = inventory(legacy);
  save(join(base, "restored.json"), after);
  c.restored = compareCopied(before, after, true);
  c.configSHA256 = sha(readFileSync(config));
  assert.equal(c.configSHA256, oldConfig);
  assert.deepEqual(after, before);
  assert(c.rollback.sourceVerified && c.rollback.configRestored);
  c.passed = true;
}

audit.install();
try {
  report.wheel = verifyWheel(
    env,
    join(pkg, "vendor/wheels/reme_ai-0.4.3-py3-none-any.whl"),
    root,
  );
  await managed();
  await migration();
  assert.deepEqual(models.stats.errors, []);
  assert(models.stats.dailyTools > 0 && models.stats.embeddings > 0);
  assert.equal(audit.children.size, 0);
  report.passed = true;
} finally {
  audit.restore();
  for (const child of audit.children) child.stdin.end();
  await Promise.all([...audit.children].map((child) => once(child, "exit")));
  await models.close();
  report.finished = new Date().toISOString();
  report.remainingChildren = audit.children.size;
  checkpoint(report.passed ? "passed" : "failed: " + report.phase);
}
