// End-to-end check without the desktop app:
//   client.js store  ->  fake connection.rpc  ->  real gateway logic  ->  real ReMe services
// then server-renders every tab to HTML so the markup can be inspected.
// Usage: node test/render.live.mjs [space] [outDir]
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import {createRequire} from 'node:module'
import {fileURLToPath} from 'node:url'
import {createGatewayLogic} from '../host/reme-panel-spaces.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const space = process.argv[2] || 'claude'
const outDir = process.argv[3] || path.join(here, '.tmp', 'render')
const runtime = createRequire('F:/肥龙专用/rc2-prep/chat/test-runtime/node_modules/')
const React = runtime('react')
const {renderToStaticMarkup} = runtime('react-dom/server')
const router = createRequire(import.meta.url)('F:/肥龙专用/work/reme-spaces/router.cjs')
const logic = createGatewayLogic(router)

let factory = null
globalThis.window = {__ModuleLoader__: {load: ({factory: f}) => { factory = f }}}
await import('../lib/client.js?' + Date.now())
assert(factory, 'client did not register a module factory')
const mod = factory(name => { if (name === 'react') return React; throw new Error('unexpected require ' + name) })

const calls = []
const rpc = {
  async call(endpoint, method, {args}) {
    calls.push(method)
    const [service, name] = method.split('/')
    if (service !== 'remePanel' || typeof logic[name] !== 'function') return {ok: false, error: {code: 'NOT_FOUND', message: 'unknown method ' + method}}
    return {ok: true, value: await logic[name](args.input)}
  },
}
mod.__test.setHost({get: key => (key === 'connection' ? {rpc} : undefined)})

// Capture the panel stylesheet through a minimal fake document, via the real apply().
let css = ''
globalThis.document = {getElementById: () => null, createElement: () => ({}), head: {appendChild: node => { css = node.textContent }}}
mod.apply({slots: {inject: () => {}, register: () => {}}, get: key => (key === 'connection' ? {rpc} : undefined)})
delete globalThis.document
assert(css.includes('.dmp-hotcard'), 'styles missing')

// Point the store at the requested space the same way the UI does.
globalThis.localStorage = {getItem: () => space, setItem: () => {}}
const store = mod.__test.createStore()
await store.loadSpaces()
await store.loadHot()
await store.loadDiagnostics()
let snap = store.getSnapshot()
assert.equal(snap.space, space)
assert.equal(snap.listStatus, 'ready', snap.listError)
assert.equal(snap.indexStatus, 'ready', snap.indexError)
assert.equal(snap.hot.status, 'ready', snap.hot.error)
assert.equal(snap.diag.status, 'ready', snap.diag.error)
const notes = snap.paths.map(p => snap.notes.get(p)).filter(Boolean)
const graph = mod.__test.buildLinkGraph(snap.paths, notes)
const kinds = {}
for (const items of graph.out.values()) for (const item of items) kinds[item.kind] = (kinds[item.kind] || 0) + 1
const hubs = notes.map(n => [graph.degree(n.path), n.path]).sort((a, b) => b[0] - a[0]).slice(0, 5)
console.log(space, 'paths', snap.paths.length, 'notes', notes.length, 'edges', graph.edges, JSON.stringify(kinds))
console.log('hubs', JSON.stringify(hubs))
console.log('hot persona', snap.hot.data.persona.length, 'rules', snap.hot.data.rules.length, 'diag healthy', snap.diag.data.health.ok)

// Search through the same path (may call the configured embedding model).
await store.runSearch('记忆')
snap = store.getSnapshot()
assert.equal(snap.search.status, 'ready', snap.search.error)
console.log('search results', snap.search.results.length)

fs.mkdirSync(outDir, {recursive: true})
const hub = hubs[0][1]
const shell = body => '<!doctype html><meta charset="utf-8"><style>body{margin:0;height:100vh;font-family:system-ui;background:#faf9f5}' + css + '</style>' + body
for (const [name, props] of [
  ['overview', {initialTab: 'overview'}],
  ['hot', {initialTab: 'hot'}],
  ['notes-links', {initialTab: 'notes', initialSelected: hub, initialDetailMode: 'links'}],
  ['notes-body', {initialTab: 'notes', initialSelected: hub, initialDetailMode: 'body'}],
  ['search', {initialTab: 'search'}],
  ['index', {initialTab: 'index'}],
  ['status', {initialTab: 'status'}],
]) {
  const html = renderToStaticMarkup(React.createElement(mod.__test.MemoryPanel, {store, ...props}))
  assert(html.includes('dmp-root'), name + ' did not render')
  fs.writeFileSync(path.join(outDir, name + '.html'), shell(html))
  console.log('rendered', name, html.length, 'chars')
}
{ const big = React.createElement(mod.__test.GraphOverlay, {title: 'hot', onClose() {}}, React.createElement(mod.__test.HotGraph, {big: true, data: snap.hot.data, focus: 'P02', onFocus() {}})); fs.writeFileSync(path.join(outDir, 'hot-big.html'), shell('<div class="dmp-root" style="height:100vh">' + renderToStaticMarkup(big) + '</div>')); console.log('rendered hot-big') }
console.log('rpc calls', calls.length, [...new Set(calls)].join(' '))
console.log('ALL OK')
