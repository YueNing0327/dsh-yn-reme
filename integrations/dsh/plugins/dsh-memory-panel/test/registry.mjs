import assert from 'node:assert/strict'
import { linkSync, mkdirSync, symlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { Context } from '@deepseek-ai/cordis'
import { remoteMethods } from '@deepseek-ai/dsh-typert-protocol'
import React from 'react'
import { act, create } from 'react-test-renderer'
import { apply, createGatewayLogic, READ_JOBS, REMOTE_METHODS } from '../package/lib/index.js'

// Real Cordis and Typert registration, real React components; only the registry,
// backend and connection transport are isolated test doubles.
export async function verifyRegistryPanel({ tmpDir, clientCode, pass }) {
  const requests = []
  const spaces = new Map()
  const path = 'digest/shared-name.md'
  const registry = {
    list: () => Array.from(spaces.values()),
    get(id) {
      if (!spaces.has(id)) throw new Error('Unknown space: ' + id)
      return spaces.get(id)
    },
  }
  const primary = 'project-primary'
  const other = 'another'
  function addSpace(id, name, port) {
    const hotDir = join(tmpDir, 'registry', id, 'hot')
    mkdirSync(hotDir, { recursive: true })
    const pools = {
      persona: [{ id: 'P', who: id, role: id }],
      rules: [{ id: 'R', scene: 'rule', constraint: id }],
      public: [{ id: 'F', title: 'public', text: 'fact-' + id }],
    }
    for (const [key, value] of Object.entries(pools)) writeFileSync(join(hotDir, key + '.json'), JSON.stringify(value))
    const entry = {
      id,
      name,
      endpoint: 'http://127.0.0.1:' + port,
      workspaceDirs: [join(tmpDir, 'work', id)],
      tokenFile: 'never-export-this',
      authToken: 'nor-this',
      requestTimeoutMs: 42000,
      hotDir,
      check() {
        if (this.offline) throw new Error('unavailable')
      },
      client: {
        async request(job, payload, space, timeout) {
          assert.equal(space, entry)
          assert.equal(timeout, 42000)
          assert.ok(READ_JOBS.has(job))
          requests.push({ id, job })
          if (entry.offline) return { ok: false, status: 401, error: 'unauthorized' }
          const result = { ok: true, status: 200, answer: '', metadata: {}, error: '' }
          if (job === 'list') result.metadata.items = [path]
          if (job === 'load') result.answer = '# note-' + id + '\n\nprivate-' + id
          if (job === 'search') result.answer = 'result-' + id + ':' + payload.query
          return result
        },
      },
    }
    spaces.set(id, entry)
    return entry
  }

  const context = new Context()
  let renderer
  try {
    const first = addSpace(primary, '初始名称', 42000)
    await apply(context, { routerFile: 'must-not-be-loaded.cjs', hotDir: first.hotDir }, { registry })
    const rpc = context.get('remePanel')
    assert.equal(rpc.typertRemote.namespace, 'remePanel')
    assert.deepEqual(remoteMethods(rpc).map((marker) => marker.method), REMOTE_METHODS)
    assert.equal(rpc.hot.length, 1)
    assert.deepEqual(rpc.spaces().spaces.map((s) => s.label), ['初始名称'])
    assert.doesNotMatch(JSON.stringify(rpc.spaces()), /tokenFile|authToken|never-export-this|nor-this/)
    assert.equal((await rpc.hot({})).ok, false)
    assert.equal((await rpc.hot({ space: 'missing' })).ok, false)
    const gate = createGatewayLogic(registry)
    READ_JOBS.add('auto_memory')
    try {
      assert.equal((await gate._call(primary, 'auto_memory', {})).status, 403)
    } finally {
      READ_JOBS.delete('auto_memory')
    }
    assert.equal(requests.length, 0)
    pass('Cordis + Typert registration', '6 named RPCs, explicit selection, immutable read gate, no credentials')

    let loaded
    new Function('window', clientCode)({ __ModuleLoader__: { load(entry) { loaded = entry } } })
    const ui = loaded.factory((name) => {
      assert.equal(name, 'react')
      return React
    }).__test
    const delayed = []
    let hold = false
    const transport = { async call(route, method, payload) {
      assert.equal(route, '/api')
      const name = method.slice('remePanel/'.length)
      assert.ok(REMOTE_METHODS.includes(name))
      const input = payload.args.input
      if (name !== 'spaces') assert.ok(input?.space)
      const wait = hold && input?.space === primary
      const value = await rpc[name](input)
      if (wait) await new Promise((resolve) => delayed.push(resolve))
      return { ok: true, value }
    } }
    ui.setHost({ get: () => ({ rpc: transport }) })
    const store = ui.createStore()
    await act(async () => {
      renderer = create(React.createElement(ui.MemoryPanel, { store, initialTab: 'hot' }))
    })
    const drawn = () => JSON.stringify(renderer.toJSON())
    assert.match(drawn(), /初始名称/)
    assert.match(drawn(), /fact-project-primary/)
    first.name = '主空间'
    const second = addSpace(other, '项目空间 B', 65535)
    await act(async () => {
      await store.loadSpaces(true)
    })
    assert.doesNotMatch(drawn(), /初始名称/)
    assert.match(drawn(), /主空间/)
    assert.match(drawn(), /项目空间 B/)
    assert.match(store.peek(path).text, /private-project-primary/)
    assert.equal((await rpc.diagnostics({ space: other })).ok, true)
    pass('React dynamic selection', 'fresh single space, rename and addition without gateway restart')

    // Hold same-query and same-filename replies from A across a switch to B.
    hold = true
    const pending = []
    await act(async () => {
      pending.push(store.runSearch('same'), store.loadHot(), store.loadDiagnostics(), store.loadList())
      pending.push(assert.rejects(store.ensureNote('digest/new.md'), { name: 'AbortError' }))
      await new Promise((resolve) => setImmediate(resolve))
    })
    hold = false
    assert.equal(delayed.length, 5)
    await act(async () => {
      const select = renderer.root.findByProps({ className: 'dmp-select dmp-space-select' })
      select.props.onChange({ target: { value: other } })
      await store.runSearch('same')
      await store.loadDiagnostics()
      delayed.forEach((resolve) => resolve())
      await Promise.all(pending)
    })
    assert.match(drawn(), /fact-another/)
    assert.doesNotMatch(drawn(), /fact-project-primary/)
    assert.equal(store.getSnapshot().search.answer, 'result-another:same')
    assert.match(store.peek(path).text, /private-another/)
    assert.equal(store.peek('digest/new.md'), undefined)
    assert.equal(store.getSnapshot().diag.space, other)
    const parallel = ui.createStore()
    await parallel.loadSpaces()
    await parallel.setSpace(primary)
    await act(async () => { await store.runSearch('parallel') })
    assert.equal(store.getSnapshot().search.answer, 'result-another:parallel')
    pass('Panel reply races', 'late list/hot/search/detail/diagnostics discarded; parallel panels independent')

    const prior = requests.length
    second.offline = true
    for (const method of ['list', 'search', 'load', 'hot', 'diagnostics']) {
      const result = await rpc[method]({ space: other, query: 'q', path })
      assert.equal(result.ok, false)
      assert.match(result.error, /another/)
    }
    await act(async () => { await store.loadSpaces() })
    assert.equal(store.getSnapshot().hot.data, null)
    assert.equal(store.peek(path), undefined)
    assert.match(drawn(), /unavailable/)
    assert.ok(requests.slice(prior).every(({ id }) => id === other))
    second.offline = false
    second.checkHot = () => { throw new Error('Invalid directory') }
    assert.match((await rpc.hot({ space: other })).error, /Invalid directory/)
    delete second.checkHot
    const link = join(tmpDir, 'registry', 'linked')
    symlinkSync(first.hotDir, link, 'junction')
    second.hotDir = link
    assert.equal((await rpc.hot({ space: other })).ok, false)
    const nested = join(tmpDir, 'registry', 'nested')
    mkdirSync(nested)
    symlinkSync(first.hotDir, join(nested, 'pools'), 'junction')
    second.hotDir = nested
    assert.equal((await rpc.hot({ space: other })).ok, false)
    for (const key of ['persona', 'rules']) writeFileSync(join(nested, key + '.json'), '[]')
    linkSync(join(first.hotDir, 'public.json'), join(nested, 'public.json'))
    assert.equal((await rpc.hot({ space: other })).ok, false)
    const beforeRemoval = requests.length
    spaces.delete(other)
    await act(async () => { await store.loadSpaces() })
    assert.equal(store.getSnapshot().space, '')
    assert.equal(store.getSnapshot().paths.length, 0)
    assert.equal(requests.length, beforeRemoval)
    assert.doesNotMatch(drawn(), /fact-project-primary|fact-another|项目空间 B/)
    pass('Panel fail-closed routing', 'offline, redirected hot directory and removal: no fallback or stale display')
  } finally {
    if (renderer) await act(async () => { renderer.unmount() })
    await context.fiber.dispose()
  }
}
