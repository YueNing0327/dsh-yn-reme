import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { act, create } from "react-test-renderer";

const bundle = await readFile(new URL("../client.js", import.meta.url), "utf8");

function editor(t, value = {}, accept = async () => true) {
  let plugin;
  vm.runInNewContext(bundle, {
    crypto: webcrypto,
    window: { __ModuleLoader__: { load(entry) { plugin = entry; } } },
  });
  const client = plugin.factory(id => {
    assert.equal(id, "react");
    return React;
  });
  assert.ok(client.inject.includes("configForms"));
  let snapshot = { status: "ready", value, user: value, revision: 7, writable: true };
  const listeners = new Set();
  const writes = [];
  function update(next) {
    snapshot = { ...snapshot, ...next };
    for (const fn of listeners) fn();
  }
  const scope = {
    getSnapshot() {
      assert.equal(this, scope);
      return snapshot;
    },
    subscribe(fn) {
      assert.equal(this, scope);
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    async mutate(ops, revision) {
      writes.push(structuredClone({ ops, revision }));
      if (!(await accept())) return false;
      const value = { ...snapshot.value, spaces: ops[0].value };
      update({ value, user: value, revision: revision + 1 });
      return true;
    },
  };
  let card;
  const cleanups = [];
  client.apply({
    configForms: {
      get(name) { assert.equal(name, "steno-memory"); return scope; },
      whileServed(names, show) {
        assert.deepEqual([...names], ["steno-memory"]);
        return show();
      },
    },
    slots: {
      inject: (_slot, render) => render(),
      register(options, component) {
        if (options.name === "plugins.row.config") {
          assert.equal(options.key, plugin.id + "#steno-memory");
          card = component;
        }
        return () => {};
      },
    },
    effect(fn) { cleanups.push(fn()); },
    get() { throw new Error("Settings must not access the panel RPC"); },
  });
  assert.equal(typeof card, "function");
  let renderer;
  act(() => { renderer = create(React.createElement(card, { view: "page" })); });
  t.after(() => {
    act(() => renderer.unmount());
    for (const cleanup of cleanups) cleanup();
    assert.equal(listeners.size, 0);
  });
  const field = name => renderer.root.findByProps({ name }).props;
  const button = title => renderer.root.findAllByType("button").find(b => b.children.includes(title)).props;
  return {
    writes, field, button,
    update(next) { act(() => update(next)); },
    view(view) { act(() => renderer.update(React.createElement(card, { view }))); },
    text: () => JSON.stringify(renderer.toJSON()),
    change(name, value) { act(() => field(name).onChange({ target: { value, checked: value } })); },
    choose(index) { act(() => renderer.root.findByType("select").props.onChange({ target: { value: index } })); },
    async click(title) {
      assert.equal(button(title).disabled, false);
      await act(async () => { await button(title).onClick(); });
    },
  };
}

test("settings: rename default and add one bound space in a single revision-fenced save", async t => {
  const ui = editor(t);
  assert.equal(ui.field("id").value, "default");
  assert.equal(ui.field("id").readOnly, true);
  assert.equal(ui.field("autoMemoryEnabled").checked, true);
  assert.equal(ui.field("autoDreamEnabled").checked, false);
  ui.change("name", "主空间");
  ui.change("workspaceDirs", "/home/personal");
  await ui.click("新增空间");
  assert.match(ui.field("id").value, /^space-[0-9a-f]{16}$/);
  assert.equal(ui.button("保存空间设置").disabled, true);
  ui.change("id", "project");
  ui.change("name", "项目空间B");
  ui.change("workspaceDirs", " /project/client \n/project/server\n");
  ui.change("autoMemoryEnabled", false);
  ui.change("autoMemoryInterval", "3");
  ui.change("autoMemoryRetryMs", "2000");
  ui.change("autoDreamEnabled", true);
  ui.change("dreamCron", "5 20 * * *");
  assert.equal(ui.field("read:default").checked, false);
  ui.change("read:default", true);
  assert.equal(ui.writes.length, 0);
  await ui.click("保存空间设置");
  assert.deepEqual(ui.writes, [{
    revision: 7,
    ops: [{ op: "set", path: ["spaces"], value: [
      { id: "default", name: "主空间", workspaceDirs: ["/home/personal"] },
      {
        id: "project", name: "项目空间B", workspaceDirs: ["/project/client", "/project/server"],
        autoMemoryEnabled: false, autoMemoryInterval: 3, autoMemoryRetryMs: 2000,
        autoDreamEnabled: true, dreamCron: "5 20 * * *", sharedReadSpaces: ["default"],
      },
    ] }],
  }]);
  assert.equal(ui.field("id").readOnly, true);
  ui.choose(0);
  assert.equal(ui.field("autoMemoryEnabled").checked, true);
  assert.equal(ui.field("read:project").checked, false);
  ui.view("summary");
  assert.match(ui.text(), /2 个独立记忆空间/);
});

test("settings: legacy rename leaves external endpoint and inherited switches untouched", async t => {
  const ui = editor(t, { endpoint: "http://127.0.0.1:52412", autoMemoryInterval: 8 });
  assert.equal(ui.field("autoMemoryEnabled").checked, false);
  assert.equal(ui.field("autoMemoryInterval").value, 8);
  assert.equal(ui.field("managed").checked, false);
  ui.change("name", "旧空间");
  await ui.click("保存空间设置");
  assert.deepEqual(ui.writes[0].ops, [{ op: "set", path: ["spaces"], value: [{ id: "default", name: "旧空间" }] }]);
});

test("settings: editing an unsaved ID through a collision never transfers an existing read grant", async t => {
  const ui = editor(t, { spaces: [
    { id: "default", name: "主空间", sharedReadSpaces: ["docs"] },
    { id: "docs", name: "文档" },
  ] });
  await ui.click("新增空间");
  ui.change("name", "开发");
  ui.change("id", "docs");
  assert.equal(ui.button("保存空间设置").disabled, true);
  ui.change("id", "docs-dev");
  await ui.click("保存空间设置");
  assert.deepEqual(ui.writes[0].ops[0].value[0].sharedReadSpaces, ["docs"]);
});

test("settings: external-only installations keep existing entries, unknown fields and IDs", async t => {
  const spaces = Array.from({ length: 5 }, (_, i) => ({
    id: "archive-" + i, name: "归档 " + i, managed: false, endpoint: "http://127.0.0.1:" + (52390 + i),
    hotDir: "/archives/hot", sharedHotDir: true, dataDir: "/archives/" + i, tokenFile: "/archive-keys/" + i,
    future: { extra: true },
  }));
  const ui = editor(t, { spaces });
  ui.view("summary");
  assert.match(ui.text(), /5 个独立记忆空间/);
  ui.view("page");
  ui.choose(2);
  assert.equal(ui.field("id").value, "archive-2");
  assert.equal(ui.field("sharedHotDir").checked, true);
  ui.change("name", "另一个名字");
  await ui.click("保存空间设置");
  const expected = structuredClone(spaces);
  expected[2].name = "另一个名字";
  assert.deepEqual(ui.writes[0].ops[0].value, expected);
});

test("settings: reject duplicate bindings, ports, IDs, names and invalid intervals before writing", async t => {
  const ui = editor(t, { spaces: [{ id: "project", name: "项目", workspaceDirs: ["/data"], endpoint: "http://127.0.0.1:52627" }] });
  assert.equal(ui.field("id").value, "default");
  ui.change("workspaceDirs", "/data/");
  assert.match(ui.text(), /工作目录重复/);
  ui.change("workspaceDirs", "/database");
  ui.change("endpoint", "http://127.0.0.1:52627");
  assert.match(ui.text(), /端口重复/);
  ui.change("endpoint", "");
  ui.change("autoMemoryInterval", "0");
  assert.match(ui.text(), /间隔须为/);
  ui.change("autoMemoryInterval", "1");
  await ui.click("新增空间");
  ui.change("name", "项目");
  assert.match(ui.text(), /显示名称重复/);
  ui.change("name", "新项目");
  ui.change("id", "project");
  assert.match(ui.text(), /空间 ID 重复/);
  assert.equal(ui.button("保存空间设置").disabled, true);
  await ui.click("放弃修改");
  assert.equal(ui.writes.length, 0);
});

test("settings: refusal keeps drafts; concurrent changes cannot be overwritten", async t => {
  const ui = editor(t, {}, async () => false);
  ui.change("name", "我的修改");
  await ui.click("保存空间设置");
  assert.match(ui.text(), /草稿已保留/);
  assert.equal(ui.field("name").value, "我的修改");
  ui.update({ revision: 8, value: { spaces: [{ id: "default", name: "外部修改" }] } });
  assert.equal(ui.button("保存空间设置").disabled, true);
  assert.match(ui.text(), /其他窗口/);
  await ui.click("放弃修改");
  assert.equal(ui.field("name").value, "外部修改");
  ui.update({ writable: false });
  assert.equal(ui.field("name").disabled, true);
  assert.equal(ui.button("新增空间").disabled, true);
  assert.equal(ui.writes.length, 1);
});
