import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { listSessions, readSession } from '../plugins/steno/lib/sessions.mjs'

const id = '00000000-0000-0000-0000-000000000001'
const cwd = process.cwd()
const event = (type, payload) => ({ type, payload, timestamp: '2026-12-17T12:00:00Z' })
const message = (role, text, phase) => event('response_item', {
  type: 'message', role, phase, content: [{ type: role === 'user' ? 'input_text' : 'output_text', text }]
})

async function fixture(t, rows, overrides = {}) {
  const home = await mkdtemp(path.join(tmpdir(), 'steno-sessions-test-'))
  t.after(() => rm(home, { recursive: true, force: true }))
  const dir = path.join(home, 'sessions', '2026', '12', '17')
  await mkdir(dir, { recursive: true })
  const header = event('session_meta', { id, cwd, ...overrides })
  await writeFile(path.join(dir, 'rollout-2026-12-17T12-00-00-' + id + '.jsonl'),
    [header, ...rows].map(row => JSON.stringify(row)).join('\n') + '\n{"partial":')
  return home
}

test('only actual user text and final answers survive duplicate events, injection and rollback', async t => {
  const injected = message('user', 'context')
  injected.payload.internal_chat_message_metadata_passthrough = {content_item_kinds:['agents_md.instructions']}
  const home = await fixture(t, [
    injected, message('user', '# AGENTS.md instructions for test'), message('user', '<environment_context>'),
    message('developer', 'dev'), message('system', 'system'),
    message('user', '# Files mentioned by the user:\nprivate\n## My request:\n真实问题'),
    event('event_msg', { type:'user_message', message:'duplicate' }),
    event('response_item', {type:'reasoning', text:'internal'}),
    event('response_item', {type:'function_call_output', output:'tool'}),
    message('assistant','progress','commentary'), message('assistant','答案','final_answer'),
    message('user','removed'), message('assistant','removed','final_answer'),
    event('event_msg',{type:'thread_rolled_back',num_turns:1})
  ])
  assert.deepEqual((await listSessions(home,cwd)).map(s => s.id), [id])
  assert.deepEqual((await readSession(home,cwd,id)).map(m => m.text), ['真实问题','答案'])
  assert.deepEqual((await readSession(home,cwd,id,1)).map(m => m.role), ['assistant'])
  await assert.rejects(readSession(home,cwd,'../' + id))
  await assert.rejects(readSession(home,cwd,id,-1))
})

test('reject mismatched metadata, workspace, and inherited child history', async t => {
  for (const overrides of [{cwd:path.join(cwd,'other')},{id:'wrong'},{forked_from_id:'parent'},{thread_source:'subagent'}]) {
    const home = await fixture(t, [message('user','private')], overrides)
    assert.deepEqual(await listSessions(home,cwd), [])
    await assert.rejects(readSession(home,cwd,id))
  }
})
