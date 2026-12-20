// Offline projection only. No selection receipt or model callback is accepted.
import { createHash } from 'node:crypto'
import { once } from 'node:events'
import { readFileSync, realpathSync } from 'node:fs'
import { resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { isDeepStrictEqual as same } from 'node:util'
import { fileURLToPath } from 'node:url'

const pin = 'bd60db64a7a3f4debbf1eafcfbd9d67f4b5e18c10f5cc7cb99d848a8dd8486f0'
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex')

class Refusal extends Error {}
function need(value, reason) {
  if (!value) throw new Refusal(reason)
}

function loadPinned(path, expected) {
  need(resolve(path) === realpathSync.native(path), 'redirected_file')
  const bytes = readFileSync(path)
  need(hash(bytes) === expected, 'pinned_asset_changed')
  return bytes
}

function verifyFiles() {
  need(!process.env.NODE_OPTIONS && !process.env.NODE_PATH && !process.env.NODE_COMPILE_CACHE, 'unexpected_node_environment')
  const files = JSON.parse(loadPinned(fileURLToPath(new URL('../../pins.pool.preview.json', import.meta.url)), pin))
  need(files[process.execPath.replaceAll('\\', '/')] && files[fileURLToPath(new URL('../../core.pool.preview.mjs', import.meta.url)).replaceAll('\\', '/')], 'unbound_program')
  for (const [file, expected] of Object.entries(files)) loadPinned(file, expected)
}
verifyFiles()
const { preview } = await import('../../core.pool.preview.mjs')

function fields(value, expected, code) {
  need(value && typeof value === 'object' && !Array.isArray(value) &&
    same(Object.keys(value).sort(), expected.split(' ').sort()), code)
}

// Python pinned.digest uses canonical JSON, UTF-8, sorted keys and no spaces.
// The allowed objects contain only fixed ASCII field names, strings, integers and null.
const canonicalKeys = 'end_line path source_id speaker start_line text time turn utterances'.split(' ')
const sourceDigest = (sources) => hash(JSON.stringify(sources, canonicalKeys))

function verifyInput(message) {
  fields(message, 'request call ordered_source_ids ordered_hashes source_sha256', 'envelope')
  const { request, call, ordered_hashes } = message
  fields(request, 'schema_version request_id question now cutoff_turn profile sources base_candidate_ids limits', 'request')
  fields(call, 'request_id stage max_tokens messages candidates', 'call')
  const { limits, sources, cutoff_turn, base_candidate_ids } = request
  fields(limits, 'max_append max_candidates max_selected max_model_tokens', 'limits')
  const cap = limits.max_candidates
  need(Number.isSafeInteger(cap) && 0 < cap && cap <= 60 &&
    limits.max_selected === Math.min(12, cap) && limits.max_model_tokens === 250 &&
    limits.max_append === Math.min(12, cap - limits.max_selected), 'limits')
  need(request.schema_version === 1 && request.profile === 'long' &&
    typeof request.question === 'string' && request.question.trim() === request.question && request.question.length &&
    typeof request.request_id === 'string' && request.request_id && call.request_id === request.request_id &&
    typeof request.now === 'string' && Number.isSafeInteger(cutoff_turn) && cutoff_turn > 0, 'identity')
  need(call.stage === 'r11-pin' && call.max_tokens === 250 && Array.isArray(call.messages) &&
    Array.isArray(call.candidates), 'call')
  need(Array.isArray(sources) && sources.length >= cap && Array.isArray(ordered_hashes) &&
    ordered_hashes.length === sources.length &&
    ordered_hashes.every((item) => typeof item === 'string' && /^[a-f0-9]{24}$/.test(item)), 'source_hashes')
  const byId = new Map()
  for (const source of sources) {
    fields(source, 'source_id path turn time start_line end_line utterances', 'source')
    const { source_id, turn, time, utterances, path } = source
    const physical = typeof path === 'string' && /^daily\/(\d{4}-\d{2}-\d{2})\/[a-z0-9_-]+-(\d{6})\.md$/i.exec(path)
    need(typeof source_id === 'string' && source_id.trim() && !byId.has(source_id) &&
      physical && Number(physical[2]) > 0 && Number(physical[2]) <= cutoff_turn &&
      ((turn === null && time === null) || (turn === Number(physical[2]) && typeof time === 'string' &&
        time.slice(0, 10) === physical[1] && Date.parse(time) <= Date.parse(request.now))) &&
      Array.isArray(utterances) && utterances.length, 'source')
    for (const utterance of utterances) {
      fields(utterance, 'text speaker', 'utterance')
      need([null, 'user', 'assistant'].includes(utterance.speaker) && typeof utterance.text === 'string', 'utterance')
    }
    byId.set(source_id, source)
  }
  need(sourceDigest(sources) === message.source_sha256, 'source_digest')
  need(Array.isArray(base_candidate_ids) && base_candidate_ids.length === cap - limits.max_append &&
    new Set(base_candidate_ids).size === base_candidate_ids.length && base_candidate_ids.every((id) => byId.has(id)), 'base')
  return byId
}

// Hard-coded at build time. A payload cannot choose which segment is protected.
const mode = 'expand'

function groupsFor(ids, bySource) {
  const groups = new Map()
  for (const id of ids) {
    const number = bySource.get(id)?.id
    need(Number.isSafeInteger(number) && number > 0, 'unbound_group')
    if (!groups.has(number)) groups.set(number, [])
    groups.get(number).push(id)
  }
  return [...groups].map(([id, source_ids]) => ({ id, source_ids }))
}

export function project(message) {
  const byId = verifyInput(message)
  const { request, ordered_source_ids: order } = message
  const { limits, base_candidate_ids: base } = request
  const split = base.length
  let expectedGroups
  const generated = preview(request, (pool, append, original, rejected, bySource) => {
    need(!rejected && bySource.size === byId.size &&
      same(pool, base.concat(append)) && append.length <= limits.max_append &&
      new Set(pool).size === pool.length && pool.length <= limits.max_candidates, 'original_pool')
    need(same(original, message.call) && same(original.candidates, groupsFor(pool, bySource)), 'original_call')
    // This experiment only applies after a full original pool. Neither the
    // original strict segment nor the original R18 segment may be displaced.
    need(pool.length === limits.max_candidates && append.length === limits.max_append, 'unfilled_original')
    need(Array.isArray(order) && order.length >= pool.length && order.length <= Math.min(60, byId.size) &&
      same(order.slice(0, pool.length), pool) && new Set(order).size === order.length &&
      order.every((id) => byId.has(id) && bySource.has(id)), 'expansion')
    // The original path binds the physical turn even where JS time/turn is null.
    // Several chunks of one new event can be admitted, never a sibling of a pooled turn.
    const turn = (id) => byId.get(id).path.match(/\/[a-z0-9_-]+-([0-9]{6})[.]md$/i)[1]
    const originalTurns = new Set(pool.map(turn))
    need(order.slice(pool.length).every((id) => !originalTurns.has(turn(id))), 'old_physical_turn')
    expectedGroups = groupsFor(order, bySource)
    return order.slice()
  })
  const { original_call: prior, call, original_source_ids: pool, appended_source_ids: append } = generated
  need(same(call.candidates, expectedGroups) && call.stage === prior.stage &&
    call.request_id === prior.request_id && call.max_tokens === prior.max_tokens &&
    same(call.messages[0], prior.messages[0]), 'group_provenance')
  return { type: 'preview', pool_mode: mode, original_call: prior, call,
    original_source_ids: pool, ordered_source_ids: order.slice(),
    original_strict_source_ids: base.slice(), strict_source_ids: order.slice(0, split),
    original_appended_source_ids: append, appended_source_ids: append.slice(),
    expanded_source_ids: order.slice(pool.length),
    original_limits: { ...limits }, expanded_limits: { ...limits, max_candidates: order.length },
    same_wire: same(call.messages, prior.messages) && call.max_tokens === prior.max_tokens,
    same_call: same(call, prior),
    source_sha256: message.source_sha256, ordered_hashes_sha256: hash(JSON.stringify(message.ordered_hashes)) }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })
  for await (const line of lines) {
    let output
    try {
      output = project(JSON.parse(line))
    } catch (error) {
      output = { type: 'error', reason: error instanceof Refusal ? error.message : 'invalid_input_or_core_failure' }
    }
    if (!process.stdout.write(JSON.stringify(output) + '\n')) await once(process.stdout, 'drain')
  }
}
