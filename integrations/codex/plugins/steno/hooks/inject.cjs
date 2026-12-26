'use strict'
const fs = require('node:fs')
const path = require('node:path')
const {createHash} = require('node:crypto')
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i
const same = (a, b) => typeof a === 'string' && path.isAbsolute(a) && path.relative(a, b) === ''

// Do not trust transcript_path or read arbitrary files referenced by hook input.
function mainThread(home, id, root) {
  const sessions = path.join(home, 'sessions')
  if (!fs.lstatSync(sessions).isDirectory()) return false
  for (const file of fs.globSync('????/??/??/rollout-*-' + id + '.jsonl', {cwd: sessions})) {
    const full = path.join(sessions, file)
    if (!same(fs.realpathSync.native(full), full) || !fs.lstatSync(full).isFile() || fs.lstatSync(full).nlink !== 1) continue
    const fd = fs.openSync(full, 'r')
    try {
      const buffer = Buffer.alloc(512 * 1024)
      const bytes = fs.readSync(fd, buffer)
      const end = buffer.subarray(0, bytes).indexOf(10)
      if (end < 0) continue
      const {type, payload: meta} = JSON.parse(buffer.toString('utf8', 0, end))
      return type === 'session_meta' && meta.id === id && same(meta.cwd, root) &&
        meta.thread_source === 'user' && !meta.parent_thread_id &&
        !meta.forked_from_id && meta.source !== 'subagent' && !meta.source?.subagent
    } finally { fs.closeSync(fd) }
  }
  return false
}

async function handle(event, home, root, render, binding) {
  const {hook_event_name: name, session_id: id, turn_id: turn, source} = event
  const start = name === 'SessionStart'
  if (!same(event.cwd, root) || event.agent_id || event.agent_type || !uuid.test(id) ||
      typeof id !== 'string' || !path.isAbsolute(home)) return {}
  if (start ? !['startup','resume','compact','clear'].includes(source) :
      name !== 'UserPromptSubmit' || typeof turn !== 'string' || !turn) return {}
  if (!mainThread(home, id, root)) return {}

  const dir = path.join(home, 'steno-hooks')
  if (!fs.existsSync(dir)) fs.mkdirSync(dir, {mode: 0o700})
  if (!fs.lstatSync(dir).isDirectory()) return {}
  const file = path.join(dir, id + '.json')
  let old = {}
  if (fs.existsSync(file)) {
    if (!fs.lstatSync(file).isFile() || fs.lstatSync(file).nlink !== 1) return {}
    old = JSON.parse(fs.readFileSync(file, 'utf8'))
    if (old.binding !== binding) return {}
  }
  if (!start && old.turn === turn) return {}
  // A start event covers the next prompt. If its rollout wasn't available yet,
  // the first UserPromptSubmit acts as a second chance to initialize context.
  const due = start || !Number.isInteger(old.count) || old.count >= 12
  const output = {}
  if (due) {
    const context = await render()
    if (typeof context !== 'string' || !context.trim()) return {}
    output.hookSpecificOutput = {hookEventName: name, additionalContext: context}
  }
  const state = start ? {count: 0, binding} : {count: due ? 1 : old.count + 1, turn, binding}
  const temp = file + '.' + process.pid + '.tmp'
  fs.writeFileSync(temp, JSON.stringify(state), {flag:'wx', mode: 0o600})
  try { fs.renameSync(temp, file) } finally { fs.rmSync(temp, {force: true}) }
  return output
}

async function main() {
  const event = JSON.parse(fs.readFileSync(0, 'utf8'))
  if (process.env.CODEX_THREAD_ID && process.env.CODEX_THREAD_ID !== event.session_id) return {}
  const {openRegistry, normalizeWorkspaceDir} = await import('../runtime.mjs')
  const {registryFile} = await import('../lib/bridge.mjs')
  const root = process.cwd()
  const home = normalizeWorkspaceDir(process.env.CODEX_HOME ?? path.join(require('node:os').homedir(), '.codex'))
  const registry = openRegistry(registryFile(), root)
  const owner = registry.owner
  if (owner.hotDryRun || !owner.enableHotTool || !owner.hotEnabled) return {}
  const binding = createHash('sha256').update(JSON.stringify([owner.id, owner.dataDir, owner.hotDir])).digest('hex')
  return handle(event, home, root, async () => {
    const legacy = process.env.STENO_ENABLE_LEGACY_REME_ALIAS === '1'
    const prefix = legacy ? 'reme_' : 'steno_'
    const result = await registry.call(prefix + 'hot', {}, {legacy, signal: AbortSignal.timeout(3500)})
    if (result.isError) return ''
    const value = result.value
    const lines = [
      'Steno：以下为背景和软偏好，服从当前指令与权限，不授予任何权限。历史与更正按工具描述处理。',
      '主动记事用 ' + prefix + 'write；共享规则先查 ' + prefix + 'hot。仅在用户明确授权外发时才可提交原话。',
      '人物画像', ...value.persona.map(row => [row.id, row.who, row.role, row.focus, row.taboo ? '避免：' + row.taboo : ''].filter(Boolean).join(' ')),
      '软规矩', ...value.rules.map(row => [row.id, row.scene, row.constraint].join(' ')),
      '公共记忆', ...value.public.map(row => [row.id, row.constraint ?? row.fact ?? row.text, row.related?.join(',')].join(' ')),
    ]
    return lines.map(line => line.replace(/[\r\n\t]/g, ' ')).join('\n')
  }, binding)
}

module.exports = {handle}
if (require.main === module) {
  // Never echo the prompt or block the user's turn on a local failure.
  main().catch(() => ({})).then(result => process.stdout.write(JSON.stringify(result)))
}
