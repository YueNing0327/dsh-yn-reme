import assert from "node:assert/strict";
import { join, resolve } from "node:path";
import test from "node:test";
import { Context } from "@deepseek-ai/cordis";
import { SessionStore } from "@deepseek-ai/dsh-session";
import { discoverWorkspaces } from "../plugins/dsh-steno-plugin/package/lib/workspace-host.mjs";

const first = resolve("project-一");
const second = resolve("project-二");

test("reads the ordered WorkspaceRegistry afresh and trusts only the registered session cwd", async () => {
  const ctx = new Context();
  try {
    const rows = [
      { id: "one", title: "同名", path: first },
      { id: "two", title: "同名", path: second },
    ];
    ctx.provide("workspaceRegistry", { list: () => rows });
    await ctx.plugin(SessionStore);
    const session = ctx.sessions.create("current", { meta: { cwd: second } });
    ctx.sessions.create("later", { meta: { cwd: first } });
    const read = (selection) => discoverWorkspaces(ctx, selection);
    const chosen = read({
      sessionId: session.id,
      workspaceId: "one",
      cwd: first,
    });
    assert.equal(chosen.session, session);
    assert.equal(chosen.sessionHeader, session.header);
    assert.deepEqual(chosen.workspaces, [
      { workspaceId: "one", path: first, name: "同名" },
      { workspaceId: "two", path: second, name: "同名" },
    ]);
    assert.equal(chosen.currentWorkspace, chosen.workspaces[1]);
    assert.equal(read().currentWorkspace, null);
    assert.equal(
      read({ sessionId: "stale", workspaceId: "one" }).currentWorkspace,
      null,
    );
    assert.equal(read({ workspaceId: "one" }).currentWorkspace.path, first);
    rows[1].title = "更名";
    assert.equal(read({ sessionId: session.id }).currentWorkspace.name, "更名");
    rows.pop();
    assert.equal(read({ workspaceId: "two" }).currentWorkspace, null);
    assert.equal(
      read({ sessionId: session.id }).currentWorkspace.workspaceId,
      null,
    );
  } finally {
    await ctx.fiber.dispose();
  }
});

test("uses indexed headers only for exact members, not for tool dispatch", () => {
  const archived = { id: "archived", cwd: first };
  const wrong = { id: "wrong", cwd: second };
  const row = {
    id: "one",
    path: first,
    title: "项目",
    sessionIds: ["archived", "wrong"],
    getSessionHeaders: () => [archived, wrong],
  };
  const ctx = { sessions: new Map(), workspaceRegistry: { list: () => [row] } };
  const result = discoverWorkspaces(ctx, { sessionId: "archived" });
  assert.equal(result.currentWorkspace.path, first);
  assert.equal(result.session, null);
  assert.equal(result.sessionHeader, archived);
  assert.equal(
    discoverWorkspaces(ctx, { sessionId: "wrong" }).sessionHeader,
    null,
  );
});

test("older hosts aggregate trusted sessions without guessing a current workspace", () => {
  const sessions = new Map();
  const ctx = {
    sessions,
    get() {
      throw new Error("not injected");
    },
  };
  function add(id, cwd, headerId = id) {
    sessions.set(id, { id, header: { id: headerId, cwd } });
  }
  add("first", first);
  add("child", join(first, "sub"));
  add("same", first);
  add("broken", second, "wrong");
  add("relative", "project");
  const { workspaces, currentWorkspace } = discoverWorkspaces(ctx, {
    sessionId: "child",
  });
  assert.deepEqual(
    workspaces.map((row) => row.path),
    [first, join(first, "sub")],
  );
  assert.equal(currentWorkspace, workspaces[1]);
  assert.equal(
    discoverWorkspaces(ctx, { sessionId: "broken" }).currentWorkspace,
    null,
  );
  assert.equal(discoverWorkspaces(ctx, { cwd: first }).currentWorkspace, null);
});
