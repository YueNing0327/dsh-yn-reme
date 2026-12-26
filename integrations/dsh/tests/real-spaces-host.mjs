// Native Cordis, DSH SessionStore/event stream, ToolRuntime, Typert service.
// No Electron renderer or real desktop profile. Never log note bodies or headers.
import assert from "node:assert/strict";
import { SystemPrompt } from "@deepseek-ai/dsh-system-prompt";
import { Context } from "@deepseek-ai/cordis";
import { updateVolatile } from "@deepseek-ai/cosmokit";
import { SessionStore } from "@deepseek-ai/dsh-session";
import { ToolRuntime } from "@deepseek-ai/dsh-tools";
import {
  createAssistantMessage,
  createUserMessage,
} from "@deepseek-ai/dsh-llm";
import { spawn, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { createServer } from "node:net";
import { join, relative } from "node:path";
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
} from "node:fs";
import { setImmediate } from "node:timers/promises";

export const sha = (value) => createHash("sha256").update(value).digest("hex");
export const read = (file) => readFileSync(file, "utf8");
export const token = (space) => read(space.tokenFile).trim();
export const batches = (space) =>
  readdirSync(join(space.dataDir, "queue")).filter((file) =>
    file.endsWith(".json"),
  );

export async function assertStopped({ pid, endpoint, dataDir }) {
  assert(pid > 0);
  assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
  const worker = workerIdentity(dataDir).pid;
  assert.throws(() => process.kill(worker, 0), { code: "ESRCH" });
  assert(!existsSync(join(dataDir, "steno-managed.pid")));
  const server = createServer();
  server.listen(Number(new URL(endpoint).port), "127.0.0.1");
  await once(server, "listening");
  await new Promise((resolve) => server.close(resolve));
  return { pid, worker, endpoint, pidGone: true, portRebound: true };
}

export function workerIdentity(dataDir) {
  const lines = read(join(dataDir, "control", "backend.log")).split(/\r?\n/);
  return JSON.parse(lines.findLast((line) => line.startsWith('{"pid":')));
}

export function auditTraffic(root, env) {
  const calls = [];
  const launches = [];
  const spaces = new Map();
  const children = new Set();
  let phase;
  const network = globalThis.fetch;

  function isolatedPort(port) {
    assert(Number(port) > 1024 && (Number(port) < 3461 || Number(port) > 3465));
  }

  function spawnImpl(exe, args, options) {
    assert.equal(exe, env.STENO_PYTHON);
    assert(args.includes("-B"));
    const settings = JSON.parse(args.at(-1));
    isolatedPort(settings.port);
    assert(!relative(root, settings.workspace).startsWith(".."));
    const child = spawn(exe, args, options);
    children.add(child);
    child.once("exit", () => children.delete(child));
    launches.push({ phase, pid: child.pid, ...settings });
    return child;
  }

  async function fetchImpl(url, opts) {
    const { origin, hostname, port, pathname } = new URL(url);
    assert.equal(hostname, "127.0.0.1");
    isolatedPort(port);
    const space = spaces.get(origin);
    const supplied = new Headers(opts.headers).get("X-ReMe-API-Token");
    const request = {
      phase,
      started: new Date().toISOString(),
      id: space?.id,
      endpoint: origin,
      job: pathname.slice(1),
      authenticated: !!supplied,
      correctToken: space && supplied === token(space),
    };
    calls.push(request);
    if (request.job === "auto_memory") {
      const body = JSON.parse(opts.body);
      request.queuedBeforeSend = batches(space).some((file) => {
        const stored = JSON.parse(read(join(space.dataDir, "queue", file)));
        return (
          stored.id === body.request_id && stored.sessionId === body.session_id
        );
      });
      request.messages = body.messages.length;
      request.marker = opts.body.match(/STENOAUTO[a-zA-Z0-9]+/)?.[0];
    }
    const start = Date.now();
    try {
      const response = await network(url, opts);
      request.status = response.status;
      const body = await response.clone().json();
      request.success = body.success;
      const trace = body.metadata?.runtime_trace;
      if (trace) {
        const {
          engine,
          multi_query,
          query_count,
          embedding_active,
          vector_hits,
          r4_reranker_active,
        } = trace;
        request.trace = {
          engine,
          multi_query,
          query_count,
          embedding_active,
          vector_hits,
          r4_reranker_active,
        };
      }
      if (request.job === "auto_memory") {
        request.daily = body.metadata?.path;
        request.modified = body.metadata?.modified;
        request.tagged = body.metadata?.auto_tag?.succeeded;
      }
      return response;
    } catch (error) {
      request.error = error.name;
      throw error;
    } finally {
      request.ms = Date.now() - start;
      appendFileSync(
        join(root, "requests.jsonl"),
        JSON.stringify(request) + "\n",
      );
    }
  }

  return {
    calls,
    launches,
    spawnImpl,
    fetchImpl,
    children,
    setPhase(label) {
      phase = label;
    },
    use(registry) {
      for (const space of registry.list()) {
        // A rejected duplicate must not replace the endpoint's actual owner.
        if (!space.fault && space.endpoint) spaces.set(space.endpoint, space);
      }
    },
    // Catch any bypass of the injected transport, including from the panel.
    install() {
      globalThis.fetch = fetchImpl;
    },
    restore() {
      globalThis.fetch = network;
    },
    credentialProbe: async (space, other) => {
      const { hostname, port } = new URL(space.endpoint);
      assert.equal(hostname, "127.0.0.1");
      isolatedPort(port);
      const response = await network(space.endpoint + "/health_check", {
        method: "POST",
        redirect: "error",
        signal: AbortSignal.timeout(5000),
        body: "{}",
        headers: {
          "Content-Type": "application/json",
          "X-ReMe-API-Token": other ? token(other) : "",
        },
      });
      await response.arrayBuffer();
      assert.equal(response.status, 401);
      return {
        target: space.id,
        credential: other?.id || "missing",
        status: response.status,
      };
    },
  };
}

// Check the interpreter's installed source against every reme/ entry in the
// supplied release wheel, not just the upstream package version string.
export function verifyWheel(env, wheel, cwd) {
  const code = [
    "import hashlib, json, sys, zipfile, importlib.util",
    "from pathlib import Path",
    "root = Path(importlib.util.find_spec('reme').origin).parent.parent",
    "assert root.is_relative_to(Path(sys.prefix))",
    "z = zipfile.ZipFile(sys.argv[1])",
    "files = [n for n in z.namelist() if n.startswith('reme/') and not n.endswith('/')]",
    "assert files and all((root/n).read_bytes()==z.read(n) for n in files)",
    "print(json.dumps(dict(python=sys.executable, version=sys.version, verifiedFiles=len(files), wheelSHA256=hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())))",
  ].join("\n");
  return JSON.parse(
    execFileSync(env.STENO_PYTHON, ["-IB", "-X", "utf8", "-c", code, wheel], {
      env,
      cwd,
      encoding: "utf8",
      windowsHide: true,
    }),
  );
}

export async function host(suite, env, audit, config = {}, workspaceRegistry) {
  const ctx = new Context();

  const baseDir = join(env.HOME, "profile");
  mkdirSync(baseDir, { recursive: true });

  try {
    ctx.provide("baseDir", baseDir);
    if (workspaceRegistry) ctx.provide("workspaceRegistry", workspaceRegistry);
    await ctx.plugin(SystemPrompt, {});
    await ctx.plugin(SessionStore);
    await ctx.plugin(ToolRuntime);
    const fiber = await ctx.plugin(
      {
        name: suite.name,
        inject: suite.inject,
        Config: suite.Config,
        apply: (scope, options) =>
          suite.apply(scope, options, {
            env,
            homeDir: env.HOME,
            baseDir,
            fetchImpl: audit.fetchImpl,
            spawnImpl: audit.spawnImpl,
          }),
      },
      config,
    );
    const registry = ctx.get("stenoMemory").registry;
    const panel = ctx.get("remePanel");
    assert.equal(panel.typertRemote.namespace, "remePanel");
    audit.use(registry);
    return {
      registry,
      panel,
      workspaces: ctx.get("stenoWorkspaces"),
      tools: ctx.tools,
      prompts: ctx.systemPrompt,
      session: (id, cwd, createdAt) =>
        ctx.sessions.create(id, {
          meta: { cwd, ...(createdAt === undefined ? {} : { createdAt }) },
        }),
      async update(spaces) {
        // Mirror the loader's volatile-only transaction, including the
        // owning fiber filter and the non-awaited emission.
        updateVolatile(fiber.config.spaces, suite.Config({ spaces }).spaces);
        const self = Object.create(fiber.ctx);
        self[Context.filter] = (owner) => owner.fiber === fiber;
        fiber.ctx.emit(self, "loader/volatile-update", [["spaces"]]);
        await registry.ready;
        audit.use(registry);
      },
      dispose: () => ctx.fiber.dispose(),
    };
  } catch (error) {
    await ctx.fiber.dispose();
    throw error;
  }
}

export async function appendTurn(session, marker, turn = 1) {
  const op = { surfaceOp: "append" };
  session.append("turn/start", { turn });
  session.append(
    "user/message",
    createUserMessage({
      source: { kind: "user" },
      content: [{ type: "text", text: "Remember " + marker }],
    }),
    op,
  );
  session.append(
    "assistant/message",
    {
      turn,
      step: 0,
      stream: [],
      message: createAssistantMessage({
        content: [{ type: "text", text: "Confirmed." }],
      }),
    },
    op,
  );
  session.append("turn/end", { turn, reason: { kind: "completed" } });
  // SessionStore's append feed is fire-and-forget. Let the capture microtasks
  // run, then the test can await the writer (and inspect the durable queue).
  await setImmediate();
}
