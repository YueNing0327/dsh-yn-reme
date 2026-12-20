import { readFileSync } from "node:fs";
import assert from "node:assert/strict";

const code = readFileSync(new URL("../lib/client.js", import.meta.url), "utf8");

const values = [];
let hookIndex = 0;
let effect;
const React = {
  createElement: (type, props, ...children) => ({ type, props, children }),
  useCallback: (fn) => fn,
  useState(initial) {
    const key = hookIndex++;
    if (!(key in values)) values[key] = initial;
    return [values[key], (value) => { values[key] = typeof value === "function" ? value(values[key]) : value; }];
  },
  useEffect: (fn) => { effect = fn; },
  useMemo: (fn) => fn(),
};

globalThis.window = {
  __ModuleLoader__: { load: (mod) => { globalThis.__loaded = mod; } },
};

new Function("window", code)(globalThis.window);

const mod = globalThis.__loaded;
assert.equal(mod.id, "@local/dsh-memory-panel", "bundle id");
assert.equal(typeof mod.factory, "function", "factory");

const requireStub = (id) => {
  if (id === "react") return React;
  throw new Error("unexpected require: " + id);
};
const exportsObj = mod.factory(requireStub);
assert.equal(typeof exportsObj.apply, "function", "exports.apply");

const registrations = [];
const sample = "daily/sample.md";
const rpcCalls = [];
let unavailable = false;
globalThis.fetch = () => assert.fail("browser must never call ReMe directly");
const rpc = {
  async call(route, method, payload) {
    rpcCalls.push({ route, method, payload });
    if (unavailable) return { ok: false, error: { message: "RPC unavailable" } };
    const result = {
      "remeStatus/list": { files: [sample], limited: false },
      "remeStatus/load": { content: "file text" },
      "remeStatus/search": { answer: "search hit" },
    }[method];
    return { ok: true, value: { ok: true, ...result } };
  },
};
const ctx = {
  slots: {
    inject: (name, cb) => cb(),
    register: (opts, component) => {
      registrations.push({ opts, component });
      return () => {};
    },
  },
  get: (name) => name === "connection" ? { rpc } : undefined,
};

exportsObj.apply(ctx);

assert.equal(registrations.length, 2, "two slot contributions");

const nav = registrations.find((entry) => entry.opts.name === "sidebar.panellist");
assert.ok(nav, "sidebar.panellist registered");
assert.equal(nav.opts.id, "memory");
assert.equal(nav.opts.order, 21);
assert.equal(nav.opts.label(), "记忆");
assert.equal(typeof nav.component, "function");
assert.equal(nav.component({ size: 18 }).type, "svg");

const main = registrations.find((entry) => entry.opts.name === "main");
assert.ok(main, "main registered");
assert.equal(main.opts.key, "memory");
assert.equal(typeof main.component, "function");

assert.deepEqual(exportsObj.inject, ["slots", "connection"]);
const render = () => { hookIndex = 0; return main.component({}); };
const settle = () => new Promise((resolve) => setImmediate(resolve));
function* descendants(node) {
  if (Array.isArray(node)) {
    for (const item of node) yield* descendants(item);
  } else if (node && typeof node === "object") {
    yield node;
    yield* descendants(node.children);
  }
}
const get = (tree, matches) => {
  const node = [...descendants(tree)].find(matches);
  assert.ok(node, "expected UI node");
  return node;
};
assert.equal(render().type, "section");
const cleanup = effect();
await settle();
get(render(), node => node.type === "li" && node.props.title === sample).props.onClick();
await settle();
assert.deepEqual(get(render(), node => node.type === "pre").children, ["file text"]);
get(render(), node => node.type === "input" && node.props["aria-label"].includes("检索")).props.onChange({ target: { value: "DSH" } });
get(render(), node => node.type === "form").props.onSubmit({ preventDefault() {} });
await settle();
assert.deepEqual(get(render(), node => node.type === "pre").children, ["search hit"]);
assert.deepEqual(rpcCalls, [
  { route: "/api", method: "remeStatus/list", payload: { args: {} } },
  { route: "/api", method: "remeStatus/load", payload: { args: { input: { path: sample } } } },
  { route: "/api", method: "remeStatus/search", payload: { args: { input: { query: "DSH", limit: 20 } } } },
]);
unavailable = true;
get(render(), node => node.type === "form").props.onSubmit({ preventDefault() {} });
await settle();
assert.match(String(get(render(), node => node.props?.role === "alert").children), /RPC unavailable/);
cleanup();

console.log("client.test ok:", JSON.stringify(registrations.map((entry) => ({
  name: entry.opts.name,
  id: entry.opts.id,
  key: entry.opts.key,
  order: entry.opts.order,
}))));