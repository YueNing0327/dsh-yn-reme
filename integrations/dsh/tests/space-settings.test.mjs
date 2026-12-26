import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { act, create } from "react-test-renderer";

const bundle = await readFile(new URL("../client.js", import.meta.url), "utf8");
const privateText = "http://127.0.0.1:52919 localhost C:\\private\\instance-token bearer-canary " +
  "dreamCron=17 23 * * * autoMemoryRetryMs=29999 queue-canary";
const error = code => ({ code, message: privateText, field: "directory" });
const session = id => ({ byId: {
  background: { id: "not-main", retainedBy: { mainView: 0 } },
  selected: { id, retainedBy: { mainView: id ? 1 : 0 } },
} });

function space(id, name, autoMemoryState = "running", pendingCount = 0) {
  return {
    id, name, autoMemoryState, pendingCount, autoMemoryEnabled: autoMemoryState !== "disabled",
    spaceStatus: autoMemoryState === "paused_by_switch" ? "paused" : "ready",
    dreamEnabled: false, lastError: privateText, validationError: null,
  };
}

function overview() {
  const paused = space("private-b", "项目 B", "paused_by_switch", 2);
  return {
    ok: true, revision: "revision-1", currentWorkspaceKey: "key-b",
    workspaces: ["A", "B"].map(name => ({
      name: "项目 " + name, key: "key-" + name.toLowerCase(), directory: "D:\\Projects\\" + name,
      workspaceId: "host-" + name, independentEnabled: false, spaceId: "default",
      independentSpaceId: name === "B" ? paused.id : null, validationError: null, switchError: null,
    })),
    spaces: [space("default", "默认空间"), paused],
    activeSessionSpace: paused, sessionError: null,
  };
}

function store(snapshot) {
  const listeners = new Set();
  const api = {
    listeners,
    getSnapshot() { assert.equal(this, api); return snapshot; },
    subscribe(fn) {
      assert.equal(this, api);
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    set(next) { snapshot = next; for (const fn of listeners) fn(); },
  };
  return api;
}

function textOf(node) {
  if (typeof node === "string") return node;
  return node.children.map(textOf).join("");
}

function assertPublic(root) {
  // Include hidden folds, native titles, accessible labels and tooltip text.
  const attrs = root.findAll(n => typeof n.type === "string").flatMap(n =>
    [n.props.title, n.props["aria-label"], n.props["aria-description"], n.props["data-tooltip"]]);
  assert.doesNotMatch([textOf(root), ...attrs].join("\n"),
    /127\.0\.0\.1|52919|localhost|instance-token|bearer-canary|cron|17 23 \*|retry|29999|queue-canary|key-[ab]|host-[AB]|private-|chat-|revision-|不(会)?收集对话|不连接模型/i);
}

async function mount(t, { view = "page", data = overview(), methods = {} } = {}) {
  let plugin, card, panel, renderer;
  const window = new EventTarget();
  window.__ModuleLoader__ = { load(entry) { plugin = entry; } };
  vm.runInNewContext(bundle, { window, AbortController, DOMException, setTimeout, clearTimeout });
  const client = plugin.factory(id => { assert.equal(id, "react"); return React; });
  assert.deepEqual([...client.inject], ["slots", "connection", "configForms"]);
  const config = store({ status: "ready", writable: true, value: { token: privateText } });
  const sessions = store(session("chat-1"));
  const workspaces = store({ items: [{ id: "host-B", title: "项目 B" }] });
  const calls = [], cleanups = [];
  const handlers = {
    "stenoWorkspaces/overview": () => data,
    "stenoWorkspaces/validateWorkspace": input => ({ ok: true, directory: input.directory }),
    ...methods,
  };
  const services = {
    sessions: { list: sessions }, workspaces: { list: workspaces },
    connection: { rpc: {
      async call(base, method, payload, signal) {
        calls.push({ base, method, payload: structuredClone(payload), signal });
        return { ok: true, value: structuredClone(await handlers[method](payload.args.input)) };
      },
    } },
  };
  client.apply({
    get: name => services[name],
    configForms: {
      get(name) { assert.equal(name, "steno-memory"); return config; },
      whileServed(names, show) { assert.deepEqual([...names], ["steno-memory"]); return show(); },
    },
    slots: {
      inject: (_slot, render) => render(),
      register(options, component) {
        if (options.name === "plugins.row.config") {
          assert.equal(options.key, plugin.id + "#steno-memory");
          card = component;
        }
        if (options.name === "main" && options.key === "memory") panel = component;
        return () => {};
      },
    },
    effect(fn) { cleanups.push(fn()); },
  });
  const element = mode => mode === "both"
    ? React.createElement("div", null, element("summary"), element("page"))
    : React.createElement(mode === "panel" ? panel : card, { view: mode });
  await act(async () => { renderer = create(element(view)); });
  const root = renderer.root;
  const all = id => root.findAllByProps({ "data-testid": id });
  const one = id => root.findByProps({ "data-testid": id });
  const toggle = label => root.findByProps({ "aria-label": label, role: "switch" });
  const button = text => root.findAllByType("button").find(b => textOf(b).startsWith(text));
  const focus = () => window.dispatchEvent(new Event("focus"));
  t.after(() => {
    act(() => renderer.unmount());
    for (const cleanup of cleanups) cleanup();
    for (const service of [config, sessions, workspaces]) assert.equal(service.listeners.size, 0);
    const count = calls.length;
    focus();
    assert.equal(calls.length, count, "focus listener released");
    for (const { base, method, payload } of calls) {
      assert.equal(base, "/api");
      assert.ok(Object.hasOwn(handlers, method), "unexpected RPC " + method);
      assert.deepEqual(Object.keys(payload), ["args"]);
      assert.deepEqual(Object.keys(payload.args), method === "remePanel/spaces" ? [] : ["input"]);
    }
  });
  return {
    root, calls, config, sessions, workspaces, one, all, toggle, button, focus,
    view: mode => act(async () => { renderer.update(element(mode)); }),
    click: label => act(async () => { toggle(label).props.onChange(); }),
    requests: () => calls.map(c => [c.method, c.payload.args.input]),
  };
}

test("settings: summary, current row, collapsed controls, host permissions and subscriptions", async t => {
  const ui = await mount(t, { view: "summary" });
  assert.match(textOf(ui.root), /当前工作区「项目 B」.*使用默认记忆库/);
  assert.equal(ui.all("steno-workspaces").length, 0);
  assert.deepEqual(ui.requests(), [["stenoWorkspaces/overview", { sessionId: "chat-1" }]]);
  await ui.view("page");
  assert.match(textOf(ui.one("steno-workspaces")), /工作区独立记忆/);
  assert.match(textOf(ui.one("steno-current-workspace")), /项目 B.*当前工作区.*本会话正在使用 项目 B.*当前对话不会迁移/);
  for (const id of ["steno-other-workspaces", "steno-auto-settings"]) {
    assert.equal(ui.one(id).findByType("button").props["aria-expanded"], false);
  }
  assert.equal(ui.button("高级").props["aria-expanded"], false);
  assert.match(textOf(ui.root), /完整对话轮次.*可能产生费用/);
  assert.equal(ui.all("steno-workspace-switch").length, 2);
  assert.equal(ui.all("steno-auto-switch").length, 2, "default once plus paused library with backlog");
  for (const input of ui.root.findAllByType("input")) {
    assert.equal(input.props.type, "checkbox");
    assert.equal(input.props.role, "switch");
    assert.equal(input.props.checked, input.props["aria-checked"]);
    assert.equal(input.props.disabled, false);
  }
  assertPublic(ui.root);
  await act(async () => { ui.config.set({ status: "ready", writable: false }); });
  assert.ok(ui.root.findAllByType("input").every(n => n.props.disabled));
  await ui.click("项目 B 独立记忆");
  await ui.click("默认记忆库 自动记忆");
  assert.equal(ui.calls.length, 1);
});

test("settings: no main session never guesses; workspace changes and focus refresh without probing", async t => {
  const data = overview();
  const ui = await mount(t, { data });
  data.currentWorkspaceKey = null;
  data.activeSessionSpace = null;
  await act(async () => { ui.sessions.set(session(null)); });
  assert.equal(ui.all("steno-current-workspace").length, 0);
  assert.match(textOf(ui.root), /当前窗口没有打开的主会话/);
  assert.equal(ui.button("已知工作区").props["aria-expanded"], true);
  data.workspaces[0].name = "项目 B";
  await act(async () => { ui.workspaces.set({ items: [{ id: "host-B", title: "项目 B" }, { id: "host-A", title: "项目 B" }] }); });
  assert.equal(ui.root.findAllByProps({ "aria-label": "项目 B 独立记忆" }).length, 2);
  for (const row of data.workspaces) assert.ok(textOf(ui.root).includes(row.directory));
  await act(async () => { ui.focus(); });
  await act(async () => { ui.button("刷新状态").props.onClick(); });
  assert.deepEqual(ui.requests().slice(1), [{}, {}, {}, { probe: true }].map(input => ["stenoWorkspaces/overview", input]));
});

test("settings: late overview cannot replace a newer main session", async t => {
  let release;
  const blocked = new Promise(resolve => { release = resolve; });
  const ui = await mount(t, { methods: {
    "stenoWorkspaces/overview": ({ sessionId }) => sessionId === "chat-1" ? blocked :
      { ...overview(), currentWorkspaceKey: "key-a" },
  } });
  await act(async () => { ui.sessions.set(session("chat-2")); });
  assert.equal(ui.calls[0].signal.aborted, true);
  await act(async () => { release(overview()); });
  assert.match(textOf(ui.one("steno-current-workspace")), /项目 A/);
});

test("settings: reject preflight errors inline, isolate invalid libraries, never echo backend text", async t => {
  const data = overview();
  data.workspaces[1].switchError = error("SHARED_BINDING");
  data.spaces.push({ ...space("private-x", "坏库"), spaceStatus: "invalid_config", validationError: error("DUPLICATE_PORT") });
  const ui = await mount(t, { data, methods: {
    "stenoWorkspaces/validateWorkspace": () => ({ ok: false, error: error("INVALID_WORKSPACE") }),
  } });
  assert.equal(ui.toggle("项目 B 独立记忆").props.disabled, true);
  assert.match(textOf(ui.one("steno-current-workspace")), /多个目录共用/);
  assert.match(textOf(ui.root), /未关联或异常的记忆库.*已单独隔离/);
  await ui.click("项目 A 独立记忆");
  assert.deepEqual(ui.requests().slice(1), [["stenoWorkspaces/validateWorkspace", { directory: "D:\\Projects\\A" }]]);
  const alert = ui.one("steno-other-workspaces").findByProps({ "data-testid": "steno-workspace-error" });
  assert.equal(alert.props.role, "alert");
  assert.match(textOf(alert), /目录无效.*拦截/);
  assert.equal(ui.all("steno-switch-receipt").length, 0);
  assertPublic(ui.root);
  await ui.view("summary");
  assert.match(textOf(ui.root), /需要留意/);
  assert.doesNotMatch(textOf(ui.root), /所有工作区共用默认记忆库/);
});

test("settings: external-only layout never claims a default destination", async t => {
  const data = overview();
  data.spaces.shift();
  for (const row of data.workspaces) {
    row.spaceId = null;
    row.switchError = error("NO_DEFAULT");
  }
  const ui = await mount(t, { data, view: "summary" });
  assert.doesNotMatch(textOf(ui.root), /所有工作区共用默认记忆库/);
  await ui.view("page");
  assert.match(textOf(ui.root), /旧版全外接布局/);
  assert.ok(ui.all("steno-workspace-switch").every(n => n.props.disabled));
  assert.equal(ui.one("steno-auto-switch").props.disabled, false);
  assertPublic(ui.root);
});

test("settings: first enable, disable, restore and idempotent receipts use the current revision", async t => {
  const data = overview();
  const row = data.workspaces[0];
  let saves = 0;
  const ui = await mount(t, { data, methods: {
    "stenoWorkspaces/setIndependent": ({ enabled }) => {
      const changed = ++saves !== 4;
      const restored = enabled && !!row.independentSpaceId;
      if (changed) data.revision = "revision-" + (saves + 1);
      row.independentSpaceId = "private-a";
      row.independentEnabled = enabled;
      row.spaceId = enabled ? row.independentSpaceId : "default";
      if (enabled && !restored) data.spaces.push(space("private-a", "项目 A"));
      return { ok: true, enabled, changed, restored, revision: data.revision, spaceId: row.independentSpaceId,
        effectiveFrom: "new_session", existingSessionsUnchanged: true };
    },
  } });
  for (const [index, pattern] of [
    /创建全新的独立记忆库.*不会复制默认库.*新会话起生效.*当前对话保持不变/,
    /新会话将改用默认记忆库.*当前对话不变.*完整保留/,
    /已恢复.*历史笔记与待处理队列.*新会话起生效.*当前对话保持不变/,
    /无需更改/,
  ].entries()) {
    const { revision } = data;
    const enabled = !row.independentEnabled;
    const start = ui.calls.length;
    const trigger = ui.toggle("项目 A 独立记忆").props.onChange;
    await act(async () => { trigger(); trigger(); });
    assert.deepEqual(ui.requests().slice(start), [
      ["stenoWorkspaces/validateWorkspace", { directory: row.directory, ...(index ? { spaceId: "private-a" } : {}) }],
      ["stenoWorkspaces/setIndependent", { directory: row.directory, enabled, revision }],
      ["stenoWorkspaces/overview", { sessionId: "chat-1" }],
    ]);
    assert.equal(ui.toggle("项目 A 独立记忆").props.checked, enabled);
    const receipt = ui.one("steno-switch-receipt");
    assert.equal(receipt.props.role, "status");
    assert.equal(receipt.props["aria-live"], "polite");
    assert.match(textOf(receipt), pattern);
    assertPublic(ui.root);
  }
});

test("settings: STALE_REVISION during preflight never borrows another window's revision or retries", async t => {
  let release;
  const data = overview();
  const ui = await mount(t, { data, methods: {
    "stenoWorkspaces/validateWorkspace": () => new Promise(resolve => { release = resolve; }),
    "stenoWorkspaces/setIndependent": () => ({ ok: false, error: error("STALE_REVISION") }),
  } });
  await ui.click("项目 B 独立记忆");
  assert.equal(ui.toggle("项目 B 独立记忆").props.disabled, true);
  data.revision = "revision-2";
  await act(async () => { ui.focus(); });
  await act(async () => { release({ ok: true }); });
  assert.deepEqual(ui.requests().slice(1), [
    ["stenoWorkspaces/validateWorkspace", { directory: "D:\\Projects\\B", spaceId: "private-b" }],
    ["stenoWorkspaces/overview", { sessionId: "chat-1" }],
    ["stenoWorkspaces/setIndependent", { directory: "D:\\Projects\\B", enabled: true, revision: "revision-1" }],
    ["stenoWorkspaces/overview", { sessionId: "chat-1" }],
  ]);
  assert.match(textOf(ui.one("steno-workspace-error")), /其他窗口.*确认后再操作/);
  assert.equal(ui.all("steno-switch-receipt").length, 0);
  assertPublic(ui.root);
});

test("settings: completing a write after switching sessions must not reload the old session", async t => {
  let release;
  const ui = await mount(t, { methods: {
    "stenoWorkspaces/overview": ({ sessionId }) => sessionId === "chat-1" ? overview() :
      { ...overview(), currentWorkspaceKey: "key-a" },
    "stenoWorkspaces/setAutoMemory": () => new Promise(resolve => { release = resolve; }),
  } });
  await ui.click("默认记忆库 自动记忆");
  await act(async () => { ui.sessions.set(session("chat-2")); });
  assert.match(textOf(ui.one("steno-current-workspace")), /项目 A/);
  await act(async () => { release({ ok: true, enabled: false, revision: "revision-2", spaceId: "default" }); });
  assert.match(textOf(ui.one("steno-current-workspace")), /项目 A/);
  assert.deepEqual(ui.requests().at(-1), ["stenoWorkspaces/overview", { sessionId: "chat-2" }]);
});

test("Desktop row detail: summary and page share the refreshed snapshot after a switch", async t => {
  const data = overview();
  const ui = await mount(t, { view: "both", data, methods: {
    "stenoWorkspaces/setIndependent": () => {
      data.revision = "revision-2";
      Object.assign(data.workspaces[1], { independentEnabled: true, spaceId: "private-b" });
      return { ok: true, enabled: true, changed: true, restored: true, revision: data.revision };
    },
  } });
  const summary = () => textOf(ui.root.findByProps({ className: "steno-ws-summary" }));
  assert.match(summary(), /使用默认记忆库/);
  await ui.click("项目 B 独立记忆");
  assert.match(summary(), /使用独立记忆库/);
  assert.match(textOf(ui.one("steno-current-workspace")), /新会话使用独立记忆库/);
  assert.equal(ui.requests().filter(([ep]) => ep.endsWith("/overview")).length, 2);
});

test("settings: an offline binding stays pinned and unsafe legacy labels never reach titles", async t => {
  const data = overview();
  Object.assign(data.spaces[1], { spaceStatus: "offline", name: "private-b" });
  Object.assign(data.workspaces[1], { independentEnabled: true, spaceId: "private-b" });
  Object.assign(data.workspaces[0], { independentEnabled: true, directory: privateText, name: privateText, validationError: error("INVALID_WORKSPACE") });
  const ui = await mount(t, { data });
  assert.equal(ui.toggle("项目 B 独立记忆").props.disabled, true);
  assert.match(textOf(ui.one("steno-current-workspace")), /服务离线.*拦截切换/);
  assert.match(textOf(ui.one("steno-current-workspace")), /本会话绑定的 .*暂不可用/);
  assert.doesNotMatch(textOf(ui.one("steno-other-workspaces")), /已开启独立记忆/);
  await ui.click("项目 B 独立记忆");
  assert.equal(ui.calls.length, 1);
  assertPublic(ui.root);
});

test("settings: five distinct automatic memory states, counts and writes independent of workspace switches", async t => {
  const data = overview();
  data.spaces.push(space("private-c", "未配", "model_unconfigured", 3),
    space("private-d", "失败", "delivery_failed", 4), space("private-e", "停用", "disabled", 5));
  const ui = await mount(t, { data, methods: {
    "stenoWorkspaces/setAutoMemory": ({ spaceId, enabled }) => {
      data.spaces[1].autoMemoryEnabled = enabled;
      data.spaces[1].autoMemoryState = enabled ? "paused_by_switch" : "disabled";
      data.revision = enabled ? "revision-3" : "revision-2";
      return { ok: true, enabled, revision: data.revision, spaceId };
    },
  } });
  const states = ui.all("steno-auto-state");
  assert.deepEqual(states.map(n => n.props["data-state"]), data.spaces.map(s => s.autoMemoryState));
  assert.deepEqual(states.map(textOf), ["运行中", "因关闭独立库暂停", "模型未配置", "投递失败", "已关闭"]);
  assert.deepEqual(ui.all("steno-pending-count").map(textOf), data.spaces.map(s => "待处理 " + s.pendingCount + " 轮"));
  assert.deepEqual(ui.all("steno-auto-switch").map(n => n.props.checked), [true, true, true, true, false]);
  assert.match(textOf(ui.root), /模型未配置或当前会话模型不可用/);
  for (const enabled of [false, true]) {
    const { revision } = data;
    await ui.click("项目 B 自动记忆");
    assert.deepEqual(ui.requests().slice(-2), [
      ["stenoWorkspaces/setAutoMemory", { spaceId: "private-b", enabled, revision }],
      ["stenoWorkspaces/overview", { sessionId: "chat-1" }],
    ]);
    assert.equal(ui.toggle("项目 B 自动记忆").props.checked, enabled);
    assert.equal(ui.toggle("项目 B 独立记忆").props.checked, false);
    assert.equal(ui.toggle("默认记忆库 自动记忆").props.checked, true);
  }
  assert.match(textOf(ui.root), /仍处于关闭状态/);
  assertPublic(ui.root);
});

test("panel: browsing is read-only, never changes the main session or invokes a write RPC", async t => {
  const ui = await mount(t, { view: "panel", methods: {
    "stenoWorkspaces/activeSession": () => ({ ok: true, activeSessionSpace: overview().activeSessionSpace }),
    "remePanel/spaces": () => ({ ok: true, enabled: true, spaces: [
      { id: "default", label: "默认空间", root: "D:\\Projects\\A", endpoint: "http://127.0.0.1:52919" },
      { id: "private-b", label: "项目 B", root: "D:\\Projects\\B", endpoint: "" },
    ] }),
    "remePanel/list": () => ({ ok: true, files: [] }),
    "remePanel/hot": () => ({ ok: true, persona: [], rules: [], public: [], files: {}, modified: {} }),
  } });
  assert.equal(ui.root.findByProps({ "data-dsh-panel": "dsh-memory-panel" }).type, "section");
  assert.deepEqual(ui.requests().filter(([method]) => method === "stenoWorkspaces/activeSession"),
    [["stenoWorkspaces/activeSession", { sessionId: "chat-1" }]]);
  assert.match(textOf(ui.one("steno-browse-space")), /正在浏览：未选择记忆库/);
  for (const [value, label] of [["default", /正在浏览：默认记忆库.*只读.*不改变/], ["private-b", /正在浏览：项目 B.*与本会话一致.*只读/]]) {
    const start = ui.calls.length;
    const select = ui.root.findByProps({ className: "dmp-select dmp-space-select" });
    await act(async () => { select.props.onChange({ target: { value } }); });
    assert.deepEqual(ui.requests().slice(start).sort(), [
      ["remePanel/hot", { space: value }], ["remePanel/list", { space: value }],
    ]);
    assert.match(textOf(ui.one("steno-session-space")), /本会话使用：项目 B/);
    assert.match(textOf(ui.one("steno-browse-space")), label);
    assertPublic(ui.root);
  }
  const before = ui.calls.length;
  await act(async () => { ui.sessions.set(session(null)); });
  assert.match(textOf(ui.one("steno-session-space")), /未关联会话/);
  assert.equal(ui.calls.length, before);
});
