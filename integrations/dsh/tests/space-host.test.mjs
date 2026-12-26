import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { Context } from "@deepseek-ai/cordis";
import Loader from "@deepseek-ai/cordis-plugin-loader";
import {
  createAssistantMessage,
  createUserMessage,
} from "@deepseek-ai/dsh-llm";
import { SessionStore } from "@deepseek-ai/dsh-session";
import { SystemPrompt } from "@deepseek-ai/dsh-system-prompt";
import { ToolRuntime } from "@deepseek-ai/dsh-tools";
import z from "@deepseek-ai/schemastery";
import * as steno from "@yuening0327/dsh-steno-plugin";

test("round-trips the volatile space list through the browser form schema", () => {
  const { spaces } = steno.Config.dict;
  assert.equal(spaces.meta.volatile, true);
  const serialized = new z(JSON.parse(JSON.stringify(spaces.toJSON())));
  delete serialized.meta.volatile;
  const form = z.object({ spaces: serialized });
  const rows = [
    {
      id: "default",
      name: "主空间",
      workspaceDirs: [],
      sharedReadSpaces: [],
      autoMemoryEnabled: false,
      autoMemoryInterval: 3,
      autoDreamEnabled: true,
      dreamCron: "0 4 * * *",
    },
  ];
  const browser = form["~standard"].validate({ spaces: rows });
  assert.equal(browser.issues, undefined);
  assert.deepEqual(browser.value.spaces, rows);
  const host = steno.Config["~standard"].validate(browser.value);
  assert.equal(host.issues, undefined);
  assert.deepEqual(host.value.spaces.get(), rows);
  assert.ok(host.value.requestTimeoutMs.get() >= 30000);
  const invalid = form["~standard"].validate({
    spaces: [{ id: "default", autoMemoryInterval: 0 }],
  });
  assert.ok(invalid.issues?.length);
});

test("Cordis loader updates the running plugin and routes a live DSH session", async () => {
  const root = await mkdtemp(join(tmpdir(), "steno-loader-"));
  const ctx = new Context();
  const requests = [];
  const tokens = new Map();
  const workspaceDir = join(root, "runtime");

  async function externalSpace(id, port) {
    const dataDir = join(root, "data", id);
    const cwd = join(root, "work", id);
    const tokenFile = join(dataDir, "control", "instance-token");
    const endpoint = "http://127.0.0.1:" + port;
    await mkdir(cwd, { recursive: true });
    await mkdir(join(dataDir, "control"), { recursive: true });
    await mkdir(join(dataDir, "hot"));
    await writeFile(
      join(dataDir, "hot", "rules.json"),
      JSON.stringify([
        {
          id,
          priority: 1,
          scene: "test",
          constraint: "only-" + id,
          anchor: "fixture",
        },
      ]),
    );
    await writeFile(join(dataDir, "hot", "persona.json"), "[]");
    await writeFile(join(dataDir, "hot", "public.json"), "[]");
    const token = randomBytes(32).toString("hex");
    await writeFile(tokenFile, token);
    tokens.set(endpoint, token);
    return {
      id,
      name: id,
      workspaceDirs: [cwd],
      managed: false,
      autoMemoryEnabled: false,
      dataDir,
      endpoint,
      tokenFile,
    };
  }
  try {
    await ctx.plugin(Loader);
    await ctx.plugin(SessionStore);
    await ctx.plugin(SystemPrompt, {});
    await ctx.plugin(ToolRuntime, {});
    // DSH 0.2.2 splits the native executor from the tool registry and
    // accepts raw call batches instead of a single decoded invocation.
    const useBatches = typeof ctx.tools.setExecutor === "function";
    if (useBatches) {
      await ctx.plugin(await import("@deepseek-ai/dsh-tool-executor-native"));
    }
    // Keep the loader, schema, strict Cordis context, DSH sessions, defineTool
    // and plugin lifecycle real. Only the network boundary is substituted.
    ctx.loader.builtins.stenoTest = {
      name: steno.name,
      inject: steno.inject,
      Config: steno.Config,
      apply(owner, input) {
        return steno.apply(owner, input, {
          homeDir: root,
          baseDir: root,
          env: {},
          spawnImpl() {
            assert.fail("external spaces must not start a process");
          },
          async fetchImpl(url, init) {
            const { origin, pathname } = new URL(url);
            const token = new Headers(init.headers).get("X-ReMe-API-Token");
            assert.ok(tokens.has(origin) && token === tokens.get(origin));
            requests.push({ origin, pathname });
            return Response.json({
              success: true,
              answer: origin,
              metadata: { health: { healthy: true } },
            });
          },
        });
      },
    };
    const initial = await externalSpace("default", 24001);
    const added = {
      ...(await externalSpace("extra", 24002)),
      autoMemoryEnabled: true,
      autoMemoryInterval: 1,
    };
    const config = {
      workspaceDir,
      enableMemoryPanel: false,
      spaces: [initial],
    };
    const id = await ctx.loader.create({
      id: "steno-instance",
      name: "cordis:stenoTest",
      config,
    });
    const entry = ctx.loader.resolve(id);
    await entry.fiber.await();
    const registry = ctx.get("stenoMemory").registry;
    assert.deepEqual(
      registry.list().map((item) => item.id),
      ["default"],
    );
    assert.equal(ctx.tools.schemas().length, 6);
    const search = ctx.tools.get("steno_search");
    assert.equal(search.parameters.type, "object");
    assert.equal(search.parameters.additionalProperties, false);
    assert.ok(!Object.hasOwn(search.parameters.properties, "readSpace"));
    await entry.update({
      config: { ...config, spaces: [{ ...initial, name: "主空间" }, added] },
    });
    // The loader emits volatile-update synchronously; reconciliation is async.
    await registry.ready;
    assert.equal(ctx.get("stenoMemory").registry, registry);
    assert.equal(ctx.tools.get("steno_search"), search);
    assert.equal(registry.get("default").name, "主空间");
    assert.equal(registry.get("extra").endpoint, added.endpoint);
    for (const space of [initial, added]) {
      const session = ctx.sessions.create(space.id, {
        meta: { cwd: space.workspaceDirs[0] },
      });
      const agent = { session };
      const context = { agent, signal: new AbortController().signal };
      const name = "steno_search";
      const runSearch = async args => useBatches
        ? (
            await ctx.tools.execute({
              ...context,
              calls: [
                {
                  type: "tool-call",
                  id: space.id,
                  name,
                  arguments: JSON.stringify(args),
                },
              ],
            })
          ).results[0].result
        : await ctx.tools.execute({
            ...context,
            callId: space.id,
            name,
            arguments: args,
          });
      const result = await runSearch({ query: "test" });
      assert.equal(result.value, space.endpoint);
      const before = requests.length;
      for (const invalid of [
        { query: "test", readSpace: "extra" },
        { query: "test", space: "extra" },
        { query: "test", queries: ["one", "two", "three"] },
      ]) {
        const denial = await runSearch(invalid);
        assert.equal(denial.isError, true);
        assert.match(denial.content[0].text, /^Error:/);
      }
      assert.equal(requests.length, before);
      assert.deepEqual(requests.at(-1), {
        origin: space.endpoint,
        pathname: "/search",
      });
      const assembly = await ctx.systemPrompt.assemble({ agent, scope: agent });
      const hot = assembly.sections.find(
        (s) => s.name === steno.HOT_SECTION_NAME,
      );
      assert.equal(hot.interpolate, false);
      assert.ok(hot.text.includes("only-" + space.id));
      assert.ok(
        !hot.text.includes(space === added ? "only-default" : "only-extra"),
      );
      session.append("turn/start", { turn: 0 });
      session.append(
        "user/message",
        createUserMessage({
          source: { kind: "user" },
          content: [{ type: "text", text: "question" }],
        }),
        { surfaceOp: "append" },
      );
      session.append(
        "assistant/message",
        {
          turn: 0,
          step: 0,
          stream: [],
          message: createAssistantMessage({
            content: [{ type: "text", text: "reply" }],
          }),
        },
        { surfaceOp: "append" },
      );
      session.append("turn/end", { turn: 0, reason: { kind: "completed" } });
      await registry.get(space.id).writer.flush();
    }
    assert.deepEqual(
      requests.filter((r) => r.pathname === "/auto_memory"),
      [{ origin: added.endpoint, pathname: "/auto_memory" }],
    );
    // Keep form validation strict, but a corrupt row read from the host
    // must reach the row validator, not fail the whole plugin fiber.
    const settings = ctx.get("stenoWorkspaces");
    assert.equal(settings.typertRemote.namespace, "stenoWorkspaces");
    const original = registry.get("extra");
    const before = requests.length;
    const invalid = {
      id: "rejected",
      autoMemoryEnabled: "not-a-boolean",
      workspaceDirs: [root],
    };
    await entry.update({
      config: { ...config, spaces: [initial, invalid, added, null] },
    });
    await registry.ready;
    const view = await settings.overview({ sessionId: "extra" });
    assert.equal(view.ok, true);
    assert.equal(view.activeSessionSpace.id, "extra");
    assert.equal(view.spaces.filter(s => s.spaceStatus === "invalid_config").length, 2);
    assert.equal(ctx.get("stenoMemory").registry, registry);
    assert.equal(registry.get("extra"), original);
    assert.equal(requests.length, before);
    await entry.fiber.dispose();
    assert.equal(ctx.tools.schemas().length, 0);
  } finally {
    await ctx.fiber.dispose();
    await rm(root, { recursive: true, force: true, maxRetries: 8 });
  }
});
