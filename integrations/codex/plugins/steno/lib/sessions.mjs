import { createReadStream } from 'node:fs'
import { lstat, readdir } from 'node:fs/promises'
import path from 'node:path'

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i

function validate(home, cwd, limit) {
  if (!path.isAbsolute(home) || !path.isAbsolute(cwd) ||
      !Number.isSafeInteger(limit) || limit < 1) throw new Error('Expected absolute paths and a positive message/session count')
}

// Never follow junctions or accept a path supplied as a session identifier.
async function* files(dir, depth = 0, id) {
  const info = await lstat(dir)
  if (!info.isDirectory() || info.isSymbolicLink()) return
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const file = path.join(dir, entry.name)
    if (depth < 3) {
      if (entry.isDirectory() && (depth ? /^\d{2}$/ : /^\d{4}$/).test(entry.name))
        yield* files(file, depth + 1, id)
    } else if (entry.isFile() && entry.name.startsWith('rollout-') && entry.name.endsWith('.jsonl')) {
      const key = entry.name.slice(-42, -6)
      if (uuid.test(key) && (!id || id === key) && (await lstat(file)).nlink === 1) yield { file, key }
    }
  }
}

async function* records(file) {
  const input = createReadStream(file, { encoding: 'utf8' })
  let pending = ''
  for await (const chunk of input) {
    let start = 0
    for (let end; (end = chunk.indexOf('\n', start)) !== -1; start = end + 1) {
      const line = pending + chunk.slice(start, end)
      pending = ''
      if (!line.trim()) continue
      let record
      try { record = JSON.parse(line) }
      catch { throw new Error('Invalid Codex session record') }
      yield record
    }
    pending += chunk.slice(start)
  }
  // Only the last unterminated line may be incomplete while Codex is appending.
  if (pending.trim()) {
    let record
    try { record = JSON.parse(pending) } catch { return }
    yield record
  }
}

function eligible(record, cwd, key) {
  const metadata = record?.payload
  return record?.type === 'session_meta' && metadata?.id === key &&
    typeof metadata.cwd === 'string' && path.isAbsolute(metadata.cwd) &&
    path.relative(cwd, metadata.cwd) === '' && !metadata.parent_thread_id &&
    !metadata.forked_from_id && metadata.source !== 'subagent' && !metadata.source?.subagent &&
    (!metadata.thread_source || metadata.thread_source === 'user')
}

export async function listSessions(home, cwd, limit = 20) {
  validate(home, cwd, limit)
  const sessions = []
  for await (const { file, key } of files(path.join(home, 'sessions'))) {
    try {
      for await (const record of records(file)) {
        if (eligible(record, cwd, key)) sessions.push({ id: key, updatedAt: (await lstat(file)).mtime.toISOString() })
        break
      }
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
  }
  return sessions.sort((a,b) => b.updatedAt.localeCompare(a.updatedAt)).slice(0, limit)
}

function extractText(message) {
  const user = message.role === 'user'
  const kinds = message.internal_chat_message_metadata_passthrough?.content_item_kinds
  return message.content.flatMap(({ type, text }, index) => {
    if (typeof text !== 'string' || type !== (user ? 'input_text' : 'output_text')) return []
    if (!user) return [text]
    if (kinds && kinds[index] !== 'user.text') return []
    if (/^\s*(?:# AGENTS\.md instructions|<\/?(?:environment_context|turn_aborted|subagent_notification|skill|image|instructions|permissions instructions|app-context)\b)/i.test(text)) return []
    if (/^\s*# (?:Files mentioned by the user|Context from my IDE)/i.test(text)) {
      const marker = /^## My request(?: for Codex)?:[ \t]*\r?\n/im.exec(text)
      return marker ? [text.slice(marker.index + marker[0].length)] : []
    }
    return [text]
  }).join('\n')
}

export async function readSession(home, cwd, id, limit = 20, onFile) {
  validate(home, cwd, limit)
  if (typeof id !== 'string' || !uuid.test(id)) throw new Error('Invalid session ID')
  for await (const { file, key } of files(path.join(home, 'sessions'), 0, id)) {
    if (onFile) await onFile(file)
    const messages = []
    let verified = false
    for await (const record of records(file)) {
      if (!verified || record.type === 'session_meta') {
        if (!eligible(record, cwd, key)) throw new Error('Session unavailable in this workspace')
        verified = true
        continue
      }
      const { type, payload, timestamp } = record
      if (type === 'event_msg' && payload?.type === 'thread_rolled_back') {
        if (!Number.isSafeInteger(payload.num_turns) || payload.num_turns < 0) throw new Error('Invalid rollback')
        let count = payload.num_turns
        while (messages.length && count) if (messages.pop().role === 'user') count--
      }
      if (type !== 'response_item' || payload?.type !== 'message' || !Array.isArray(payload.content)) continue
      if (payload.role !== 'user' && !(payload.role === 'assistant' && payload.phase === 'final_answer')) continue
      const text = extractText(payload)
      if (text.trim()) messages.push({ role: payload.role, text, timestamp })
    }
    if (verified) return messages.slice(-limit)
  }
  throw new Error('Session unavailable in this workspace')
}
