import { createHash } from 'node:crypto';
import { existsSync, readFileSync, unlinkSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import {
  acquireLease, containsCredential, direct, normalizeWorkspaceDir, ToolFailure, writeState,
} from '../runtime.mjs';
import { listSessions, readSession } from './sessions.mjs';
import { setRule } from './rules.mjs';

const hash = data => createHash('sha256').update(JSON.stringify(data)).digest('hex');
const home = () => process.env.CODEX_HOME ?? join(homedir(), '.codex');
export const registryFile = () => process.env.STENO_REGISTRY ?? join(home(), 'steno', 'registry.json');
const string = maxLength => ({ type: 'string', minLength: 1, maxLength });
const id = string(36);
const line = { type: 'integer', minimum: 1, maximum: Number.MAX_SAFE_INTEGER };
const limit = { ...line, maximum: 50 };
const range = { id, start: line, end: line };

function definitions(legacy, owner) {
  const tools = [];
  function add(name, description, properties, required = [], write = false) {
    if (write && owner?.enableWriteTools === false) return;
    const external = name === 'steno_save';
    tools.push({
      name: legacy ? name.replace(/^steno_/, 'reme_') : name,
      description: legacy ? description.replaceAll('steno_', 'reme_') : description,
      inputSchema: { type: 'object', properties, required, additionalProperties: false },
      annotations: { readOnlyHint: !write, openWorldHint: external },
    });
  }
  add('steno_status', '检查绑定空间服务。Check the bound library’s health, not write or recall success.', {});
  if (owner?.enableHotTool !== false && owner?.hotEnabled !== false) {
    add('steno_set_rule', '仅用户明确要求时发布可共享的软规则，先 steno_hot 查重。Publish only on request. To update an added rule, pass its id and previous constraint together.', {
      scene: string(80), constraint: string(300), id: string(16), previous: string(300),
    }, ['scene', 'constraint'], true);
  }
  add('steno_preview', '在本机预览同一上海日的完整问答和 SHA-256 指纹，不外发。Local preview only: select 1–50 messages by inclusive transcript lines. Use steno_write for direct notes.',
    range, Object.keys(range));
  add('steno_save', '仅用户明确批准此选段、空间和外发时，向外部 DeepSeek 提交。Submit only the exact steno_preview selection after explicit user authorization for external processing. A digest is not consent.', {
    ...range, digest: { ...string(64), pattern: '^[a-f0-9]{64}$' },
    authorize_external: { type: 'boolean', const: true, description: '确认已获外发授权 / Explicit user consent required.' },
  }, [...Object.keys(range), 'digest', 'authorize_external'], true);
  add('codex_sessions', '列本工作区的 Codex 主会话。List local main-thread sessions for this workspace only.', { limit });
  add('codex_transcript', '按会话 ID 和可选关键词核对原话，行号从 1 开始。Read local user and final assistant messages, excluding rolled-back turns.', {
    id, query: string(4096), limit,
  }, ['id']);
  return tools;
}

function preview(owner, cwd, rows, { id, start, end }) {
  if (start > end || end > rows.length || end - start >= 50) throw new ToolFailure('Select 1–50 existing messages.');
  const selection = rows.slice(start - 1, end);
  if (selection[0].role !== 'user' || selection.at(-1).role !== 'assistant') {
    throw new ToolFailure('Select completed exchanges.');
  }
  const day = row => new Date(Date.parse(row.timestamp) + 8 * 3600000).toISOString().slice(0, 10);
  const date = day(selection[0]);
  if (selection.some(row => day(row) !== date)) throw new ToolFailure('Split by Shanghai calendar date.');
  if (selection.some(row => containsCredential(row.text))) throw new ToolFailure('Potential credential in selection.');
  const scope = owner.id;
  const destination = 'Steno / ' + scope + ' / DeepSeek';
  const digest = hash([destination, cwd, owner.endpoint, owner.dataDir, owner.tokenDigest, id, selection]);
  return { date, selection, digest, scope, destination };
}

async function submit(registry, id, { selection, digest, scope, date }) {
  const { owner } = registry;
  const session_id = 'codex-' + id;
  const messages = selection.map(row => ({
    id: hash([session_id, row.timestamp, row.role, row.text]), name: row.role, role: row.role,
    content: [{ type: 'text', text: row.text }], created_at: row.timestamp,
  }));
  const control = normalizeWorkspaceDir(join(owner.dataDir, 'control'));
  const ledger = direct(join(control, 'steno-save-' + session_id + '.json'));
  const lock = acquireLease(direct(ledger + '.lock'));
  try {
    const claims = existsSync(ledger) ? JSON.parse(readFileSync(ledger, 'utf8')) : {};
    if (messages.some(message => Object.hasOwn(claims, message.id))) {
      throw new ToolFailure('Already submitted or pending; check the receipt before retrying.');
    }
    // Claim individual messages before sending. A lost HTTP response must not allow overlap or replay.
    function mark(state) {
      registry.assertCurrent();
      lock();
      for (const message of messages) claims[message.id] = { request_id: digest, state };
      writeState(direct(ledger), claims);
    }
    mark('pending');
    const result = await owner.client.request('auto_memory', {
      session_id, messages, date, request_id: digest, memory_hint: '',
    }, owner, 270000);
    if (!result.ok) throw new ToolFailure('Unconfirmed submission. Inspect the receipt; do not resend.');
    mark('acknowledged');
    const { path = null, created, modified, n_messages } = result.metadata;
    return { acknowledged: true, scope, request_id: digest, path, created, modified, n_messages };
  } finally { unlinkSync(lock()); }
}

export function codexExtensions({ file, cwd, legacy, registry }) {
  const owner = registry?.owner;
  const policy = registry?.document.codex?.spaces?.[owner?.id];
  const tools = definitions(legacy, owner);
  const previews = new Set();
  async function call(rawName, args) {
    const name = legacy ? rawName.replace(/^reme_/, 'steno_') : rawName;
    // Preview, transcript and session listing are local-only: no HTTP request, including probes.
    if (name === 'steno_status') {
      await owner.check();
      return { scope: owner.id, healthy: true };
    }
    if (name === 'steno_set_rule') {
      await owner.check();
      return setRule(args, { registry, file, cwd, policy });
    }
    const { id, limit, query, digest, authorize_external } = args;
    const profile = normalizeWorkspaceDir(home());
    if (name === 'codex_sessions') return listSessions(profile, cwd, limit ?? 20);
    const rows = (await readSession(profile, cwd, id, Number.MAX_SAFE_INTEGER))
      .map((row, index) => ({ ...row, line: index + 1 }));
    if (name === 'codex_transcript') {
      return rows.filter(row => !query || row.text.toLowerCase().includes(query.toLowerCase())).slice(-(limit ?? 20));
    }
    const result = preview(owner, cwd, rows, args);
    if (name === 'steno_preview') {
      previews.add(result.digest);
      return result;
    }
    if (name !== 'steno_save' || authorize_external !== true || policy?.allowExternalSave !== true) {
      throw new ToolFailure('External save is not authorized for this workspace.');
    }
    if (digest !== result.digest || !previews.has(digest)) throw new ToolFailure('Preview mismatch. Preview again.');
    await owner.check();
    registry.assertCurrent();
    return submit(registry, id, result);
  }
  return { tools, call };
}
