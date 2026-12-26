import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { act, create } from "react-test-renderer";

// Exercise the published client, not the separate legacy panel package.
const bundle = await readFile(new URL("../client.js", import.meta.url), "utf8");
const privateText = "private-space http://127.0.0.1:55777 port=55777 token=secret cron=0 23 * * * retry=60 queue-body";
const publicText = node => typeof node === "string" ? node : node.children.map(publicText).join("");
const response = value => ({ ok: true, value: { ok: true, ...value } });

function assertPublic(root) {
  const labels = root.findAll(node => typeof node.type === "string")
    .flatMap(node => [node.props.title, node.props["aria-label"], node.props["data-tooltip"]]);
  assert.doesNotMatch([publicText(root), ...labels].join("\n"),
    /private-space|127\.0\.0\.1|55777|secret|cron|retry|queue-body|internal-folder/);
}

function observable(initial) {
  const listeners = new Set();
  let value = initial;
  return {
    listeners,
    list: {
      getSnapshot: () => value,
      subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    },
    change(next) { value = next; for (const listener of listeners) listener(); },
  };
}

const main = id => ({ byId: { [id]: { id, retainedBy: { mainView: 1 } } } });
const twins = [
  { id: "private-space-a", label: "同名", root: "D:\\work\\东\\项目" },
  { id: "private-space-b", label: "同名", root: "D:\\work\\西\\项目" },
];

async function mount(t, call, initialTab = "overview") {
  let entry, renderer;
  vm.runInNewContext(bundle, { AbortController, DOMException, window: {
    __ModuleLoader__: { load(plugin) { entry = plugin; } },
  } });
  const ui = entry.factory(() => React).__test;
  const sessions = observable(main("first"));
  const workspaces = observable({ items: [] });
  const host = { sessions, workspaces, connection: { rpc: {
    call: (_base, method, { args }, signal) => call(method, args.input, signal),
  } } };
  ui.setHost({ get: key => host[key] });
  const store = ui.createStore();
  await act(async () => { renderer = create(React.createElement(ui.MemoryPanel, { initialTab, store })); });
  t.after(async () => {
    await act(async () => { renderer.unmount(); });
    assert.equal(sessions.listeners.size + workspaces.listeners.size, 0);
  });
  const { root } = renderer;
  const select = () => root.findByProps({ className: "dmp-select dmp-space-select" });
  return { root, ui, store, sessions, workspaces, select,
    pick: index => act(async () => { select().props.onChange({ target: { value: twins[index].id } }); }),
    scope: kind => publicText(root.findByProps({ "data-testid": "steno-" + kind + "-space" })),
  };
}

test("panel distinguishes duplicate paths, rejects stale session and search results, and never replaces a removed choice", async t => {
  let spaces = twins;
  let releasePin, releaseSearch, oldSignal;
  const panel = await mount(t, async (method, input, signal) => {
    if (method === "stenoWorkspaces/activeSession") {
      const index = input.sessionId === "first" ? 0 : 1;
      if (input.sessionId === "delayed") {
        oldSignal = signal;
        await new Promise(resolve => { releasePin = resolve; }); // transport ignores cancellation
      }
      return response({ activeSessionSpace: { id: twins[index].id, name: spaces[index]?.label || "旧记录" } });
    }
    if (method === "remePanel/spaces") return response({ spaces });
    if (method === "remePanel/search") {
      await new Promise(resolve => { releaseSearch = resolve; });
      return response({ answer: privateText });
    }
    if (method === "remePanel/list") return response({ files: [] });
    if (method === "remePanel/hot") return response({ public: [], rules: [], persona: [] });
    throw new Error(method);
  });
  assert.deepEqual(panel.select().findAllByType("option").slice(-2).map(publicText), ["同名 · 东\\项目", "同名 · 西\\项目"]);
  await panel.pick(1);
  assert.match(panel.scope("session"), /东\\项目/);
  assert.match(panel.scope("browse"), /西\\项目.*只读/);
  await act(async () => { panel.sessions.change(main("delayed")); });
  assert.match(panel.scope("session"), /正在确认/);
  let search;
  await act(async () => { search = panel.store.runSearch("旧查询"); });
  await panel.pick(0);
  await panel.pick(1);
  await act(async () => { panel.sessions.change(main("first")); });
  assert.equal(oldSignal.aborted, true);
  await act(async () => { releasePin(); releaseSearch(); await search; });
  assert.match(panel.scope("session"), /东\\项目/);
  assert.equal(panel.store.getSnapshot().search.status, "idle");
  spaces = [{ ...twins[0], label: "改名" }];
  await act(async () => { panel.workspaces.change({ items: [{ title: "改名" }] }); });
  assert.match(panel.scope("session"), /改名/);
  assert.equal(panel.store.getSnapshot().space, "");
  await act(async () => { await panel.store.loadSpaces(); });
  assert.equal(panel.store.getSnapshot().space, ""); // no localStorage in this renderer
  assertPublic(panel.root);
});

test("panel suppresses transport, business, timeline and diagnostic details but preserves safe metrics", async t => {
  let failed = false;
  const panel = await mount(t, async method => {
    if (method === "stenoWorkspaces/activeSession") return response({ sessionError: { message: privateText } });
    if (method === "remePanel/spaces") return response({ spaces: [{
      id: "private-space", label: "private-space", root: "D:\\internal-folder\\control\\instance-token", endpoint: privateText,
    }] });
    if (method === "remePanel/list") throw new Error(privateText);
    if (method === "remePanel/hot") return { ok: false, error: { code: "NOT_FOUND", message: privateText } };
    if (failed) return response({ ok: false, status: 409, error: privateText });
    return response({
      health: { ok: true, metadata: { health: { healthy: true, version: "0.4.3", components: {
        embedding_store: { [privateText]: { model_name: privateText, memory: privateText, dimensions: 1024 } },
      } } } },
      status: { ok: true, metadata: { status: { memory: { process_rss: "25.70 MiB", components_total: privateText } } } },
    });
  }, "status");
  assert.match(publicText(panel.root), /0\.4\.3.*25\.70 MiB.*1024 维/);
  assert.match(panel.store.getSnapshot().listError, /读取失败/);
  assert.match(panel.store.getSnapshot().hot.error, /未加载/);
  assertPublic(panel.root);
  failed = true;
  await act(async () => { await panel.store.loadDiagnostics(); });
  assert.match(publicText(panel.root), /配置已更改/);
  assertPublic(panel.root);
  const runtime = { status: "error", error: privateText, data: {
    autoMemory: { recentTasks: [{ phase: "failed", error: privateText, turns: 3, messages: 6 }] },
  } };
  const timeline = create(React.createElement(panel.ui.TimelineCard, { runtime }));
  assert.match(publicText(timeline.root), /3 轮 · 6 条消息/);
  assertPublic(timeline.root);
  timeline.unmount();
});

test("hot layer never displays absolute data paths or free-form release metadata", async t => {
  const { root } = await mount(t, async method => {
    if (method === "remePanel/spaces") return response({ spaces: [twins[0]] });
    if (method === "remePanel/hot") return response({
      public: [], persona: [], rules: [], release: { count: 2, tokens: privateText },
      files: { rules: "D:\\internal-folder\\rules.json", persona: privateText },
    });
    return response({ files: [] });
  }, "hot");
  assert.match(publicText(root), /已发布 2 条/);
  assertPublic(root);
});

test("search exposes note content, not error prose, config paths or malformed line metadata", async t => {
  const { store, root } = await mount(t, async (method, input) => {
    if (method === "remePanel/spaces") return response({ spaces: [twins[0]] });
    if (method === "remePanel/hot") return response({ public: [], persona: [], rules: [] });
    if (method === "remePanel/search") {
      const results = [{ path: "/internal-folder/settings.yaml", text: privateText, start_line: 1, end_line: 2 }];
      results.push({ path: "digest/test.md", text: privateText, start_line: privateText, end_line: 3 });
      if (input.query === "正常") results.push({ path: "digest/test.md", text: "正常片段", start_line: 2, end_line: 3 });
      return response({ metadata: { results, counts: { vector: privateText }, empty_result: { message: privateText } } });
    }
    return response({ files: ["D:\\internal-folder\\settings.yaml"] });
  }, "search");
  assert.equal(store.getSnapshot().paths.length, 0);
  await act(async () => { await store.runSearch("空结果"); });
  assert.match(publicText(root), /没有匹配的内容/);
  assertPublic(root);
  await act(async () => { await store.runSearch("正常"); });
  assert.match(publicText(root), /digest\/test.md:2-3.*正常片段/);
  assertPublic(root);
});
