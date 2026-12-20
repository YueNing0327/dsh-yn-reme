// Live read-only test of the gateway logic against the five local ReMe services.
import assert from 'node:assert/strict'
import {createRequire} from 'node:module'
import {createGatewayLogic} from '../host/reme-panel-spaces.mjs'

const router = createRequire(import.meta.url)('F:/肥龙专用/work/reme-spaces/router.cjs')
const logic = createGatewayLogic(router)

const spaces = logic.spaces()
assert.equal(spaces.ok, true)
assert.equal(spaces.spaces.length, 5)
console.log('spaces', spaces.enabled, spaces.spaces.map(s => s.id + '@' + s.endpoint).join(' '))

for (const {id} of spaces.spaces) {
  const list = await logic.list({space: id})
  assert.equal(list.ok, true, id + ' list: ' + list.error)
  const first = list.files.find(f => f.endsWith('.md')) || list.files[0]
  const load = first ? await logic.load({space: id, path: first}) : {ok: true, content: ''}
  assert.equal(load.ok, true, id + ' load: ' + load.error)
  const diag = await logic.diagnostics({space: id})
  console.log(id, 'files', list.files.length, 'first', first, 'bytes', (load.content || '').length, 'mtime', load.mtime, 'health', diag.health.ok)
}

const search = await logic.search({space: 'gemini', query: 'Antigravity', limit: 3})
assert.equal(search.ok, true, search.error)
console.log('search gemini results', (search.metadata.results || []).length)

// Rejections
assert.equal((await logic.list({space: 'nope'})).ok, false)
assert.equal((await logic.list({})).ok, false)
assert.equal((await logic.load({space: 'gemini', path: '../x.md'})).ok, false)
assert.equal((await logic.load({space: 'gemini', path: 'C:/x.md'})).ok, false)
assert.equal((await logic.load({space: 'gemini', path: 'a/b.jsonl'})).ok, false)

const hot = logic.hot()
assert.equal(hot.ok, true, hot.error)
console.log('hot persona', hot.persona.length, 'rules', hot.rules.length, 'public', hot.public.length, 'release tokens', hot.release?.tokens)
console.log('ALL OK')
