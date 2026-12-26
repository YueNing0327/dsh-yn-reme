import { createHash, randomUUID } from 'node:crypto';
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmdirSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { DEFAULT_HOT_MAX_TOKENS, DEFAULT_HOT_ORDER } from './config.mjs';

export const HOT_SECTION_NAME = 'steno-hot-layer';
export const HOT_LAYER_VERSION = '3.2.0';

let tokenizerName = 'builtin-heuristic-v1';
let tokenizerFn = heuristicCountTokens;

try {
  const [{ Tiktoken }, ranksModule] = await Promise.all([
    import('js-tiktoken/lite'),
    import('js-tiktoken/ranks/o200k_base'),
  ]);
  const ranks = ranksModule.default ?? ranksModule;
  const encoder = new Tiktoken(ranks);
  tokenizerFn = text => encoder.encode(text, [], []).length;
  tokenizerName = 'js-tiktoken/o200k_base';
} catch {
  // Zero-dependency fallback when js-tiktoken is not installed in the host profile.
}

export function getTokenizerName() {
  return tokenizerName;
}

export function heuristicCountTokens(text) {
  if (!text) return 0;
  let tokens = 0;
  let asciiRun = 0;
  for (const ch of text) {
    const code = ch.codePointAt(0);
    if (code <= 0x7f) {
      if (/\s/.test(ch)) {
        if (asciiRun > 0) {
          tokens += Math.ceil(asciiRun / 4);
          asciiRun = 0;
        }
      } else {
        asciiRun += 1;
      }
    } else {
      if (asciiRun > 0) {
        tokens += Math.ceil(asciiRun / 4);
        asciiRun = 0;
      }
      // Conservative bilingual estimate for CJK / non-ASCII code points.
      tokens += 1;
    }
  }
  if (asciiRun > 0) {
    tokens += Math.ceil(asciiRun / 4);
  }
  return tokens;
}

export const countTokens = text => tokenizerFn(text);

const POOL_FIELDS = {
  rules: ['id', 'scene', 'constraint', 'anchor'],
  persona: ['id', 'who', 'role', 'taboo', 'focus'],
};

function readPool(directory, pool) {
  const root = join(directory, `${pool}.json`);
  const filePath = existsSync(root) ? root : join(directory, 'pools', `${pool}.json`);
  if (pool === 'public' && !existsSync(filePath)) return [];
  const parsed = JSON.parse(readFileSync(filePath, 'utf8').replace(/^\uFEFF/, ''));
  const rows = pool === 'public' && !Array.isArray(parsed) ? parsed.public : parsed;
  if (!Array.isArray(rows)) {
    throw new Error(`${filePath}: expected an array`);
  }
  return rows.map((row, index) => {
    if (pool === 'public') {
      const text = row?.fact ?? row?.text ?? row?.constraint;
      if (!row?.id || typeof text !== 'string' || !text.trim()) throw new Error('Invalid public entry at ' + index);
      return { pool, id: String(row.id), text, priority: [1, 2, 3, 4].includes(row.priority) ? row.priority : 3 };
    }
    if (
      !row ||
      !POOL_FIELDS[pool].every(key => typeof row[key] === 'string' && row[key].trim()) ||
      ![1, 2, 3, 4].includes(row.priority)
    ) {
      throw new Error(`${filePath}: invalid entry at index ${index}`);
    }
    return { ...row, pool };
  });
}

function sanitizeField(value) {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replace(/[\r\n\t]+/g, ' ')
    .trim();
}

function formatLine(row) {
  if (row.pool === 'public') return '- [' + sanitizeField(row.id) + '] ' + sanitizeField(row.text);
  if (row.pool === 'rules') {
    return `- [${sanitizeField(row.id)}][P${row.priority}] ${sanitizeField(row.scene)} -> ${sanitizeField(row.constraint)} 〔${sanitizeField(row.anchor)}〕`;
  }
  return `- ${sanitizeField(row.who)}：称呼=${sanitizeField(row.who)} 角色=${sanitizeField(row.role)} 禁区=${sanitizeField(row.taboo)} 关注=${sanitizeField(row.focus)}`;
}

function buildFrame({ rules, persona, public: facts }) {
  return [
    '<steno-hot v="1">',
    '<rules>',
    ...rules,
    '</rules>',
    '<persona>',
    ...persona,
    '</persona>',
    ...(facts.length ? ['<public>', ...facts, '</public>'] : []),
    '</steno-hot>',
  ].join('\n');
}

export function packHotLayer(directory, { maxTokens = DEFAULT_HOT_MAX_TOKENS } = {}) {
  const rows = ['rules', 'persona', 'public'].flatMap(pool => readPool(directory, pool));
  rows.sort((a, b) => a.priority - b.priority || (a.id > b.id) - (a.id < b.id));
  const sections = { rules: [], persona: [], public: [] };
  let text = buildFrame(sections);
  let tokens = countTokens(text);
  const included = [];
  const skipped = [];

  for (const row of rows) {
    sections[row.pool].push(formatLine(row));
    const candidate = buildFrame(sections);
    const candidateTokens = countTokens(candidate);
    if (candidateTokens > maxTokens) {
      sections[row.pool].pop();
      skipped.push({
        id: row.id,
        pool: row.pool,
        need: candidateTokens - tokens,
        left: maxTokens - tokens,
      });
      continue;
    }
    text = candidate;
    tokens = candidateTokens;
    included.push({ id: row.id, pool: row.pool, priority: row.priority });
  }

  return {
    text,
    tokens,
    included,
    skipped,
    sha256: createHash('sha256').update(text).digest('hex'),
    tokenizer: getTokenizerName(),
  };
}

export function appendTrace(directory, row) {
  if (!directory) return;
  mkdirSync(directory, { recursive: true });
  appendFileSync(join(directory, 'injections.jsonl'), JSON.stringify(row) + '\n', 'utf8');
}

export async function recordTruncation(directory, rows) {
  if (!directory || rows.length === 0) return;
  mkdirSync(directory, { recursive: true });
  const lock = join(directory, 'truncated.lock');
  const file = join(directory, 'truncated.json');
  const temp = join(directory, `truncated-${randomUUID()}.tmp`);

  for (let attempt = 0; ; attempt++) {
    try {
      mkdirSync(lock);
      break;
    } catch (error) {
      if (error.code !== 'EEXIST' || attempt === 49) throw error;
      await setTimeout(20);
    }
  }

  try {
    let history = [];
    try {
      history = JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
    writeFileSync(temp, JSON.stringify([...history, ...rows], null, 2) + '\n', 'utf8');
    renameSync(temp, file);
    appendFileSync(
      join(directory, 'truncation.jsonl'),
      rows.map(row => JSON.stringify({ type: 'truncated', ...row }) + '\n').join(''),
      'utf8',
    );
  } finally {
    try {
      rmSync(temp, { force: true });
    } finally {
      rmdirSync(lock);
    }
  }
}

/**
 * Create a stateful hot-layer controller with WeakMap session snapshots + lastGood fallback.
 */
export function createHotLayerController(configSource, logger = console) {
  const getConfig = typeof configSource === 'function' ? configSource : () => configSource;
  const sessions = new WeakMap();
  let lastGood = null;

  function loadSnapshot() {
    const config = getConfig();
    if (!config.hotDir) return null;
    if (config.id) config.checkHot();
    if (!existsSync(config.hotDir)) {
      if (lastGood) return lastGood;
      return null;
    }
    try {
      const packed = packHotLayer(config.hotDir, { maxTokens: config.hotMaxTokens });
      lastGood = packed;
      return packed;
    } catch (error) {
      if (config.id) throw new Error('[' + config.id + '] Hot-layer read failed: ' + error.message);
      logger?.error?.(`${HOT_SECTION_NAME}: pack failed, using lastGood: ${error.message}`);
      return lastGood;
    }
  }

  function renderForContext(ctx, context) {
    const config = getConfig();
    if (!config.hotDir || config.hotDryRun) return '';

    const agentCtx = context?.agent?.ctx;
    if (
      config.skipChatPreset &&
      agentCtx &&
      ctx.get?.('agentPresets')?.composedPreset?.(agentCtx) === 'chat'
    ) {
      return '';
    }

    const session = context?.session;
    if (!session) return '';

    if (sessions.has(session)) {
      return sessions.get(session).text;
    }

    const snap = loadSnapshot();
    if (!snap) return '';

    sessions.set(session, snap);

    const at = new Date().toISOString();
    const sessionId = session.id ?? 'unknown';

    if (config.evidenceDir && snap.skipped.length > 0) {
      void recordTruncation(
        config.evidenceDir,
        snap.skipped.map(row => ({ ...row, sessionId, at })),
      ).catch(error => logger?.error?.(`${HOT_SECTION_NAME}: truncation audit failed: ${error.message}`));
    }

    const row = {
      type: 'system-prompt-attached',
      at,
      pid: process.pid,
      sessionId,
      pluginVersion: HOT_LAYER_VERSION,
      order: config.hotOrder ?? DEFAULT_HOT_ORDER,
      tokenizer: snap.tokenizer,
      tokens: snap.tokens,
      included: snap.included,
      skipped: snap.skipped.length,
      sha256: snap.sha256,
    };

    if (config.evidenceDir) {
      try {
        appendTrace(config.evidenceDir, row);
      } catch (error) {
        logger?.error?.(`${HOT_SECTION_NAME}: audit failed: ${error.message}`);
      }
    }

    logger?.info?.(`${HOT_SECTION_NAME}: ${JSON.stringify(row)}`);
    return snap.text;
  }

  return {
    loadSnapshot,
    renderForContext,
    getLastGood: () => lastGood,
    hasSessionSnapshot: session => Boolean(session && sessions.has(session)),
  };
}

export function attachHotLayer(ctx, configSource) {
  const getConfig = typeof configSource === 'function' ? configSource : () => configSource;
  const config = getConfig();
  const controller = createHotLayerController(getConfig, ctx.logger);

  if (!config.hotDir) {
    ctx.logger?.info?.(`${HOT_SECTION_NAME}: hotDir not configured; hot-layer attachment disabled.`);
    return { controller, attached: false };
  }

  if (!ctx.systemPrompt || typeof ctx.systemPrompt.section !== 'function') {
    ctx.logger?.warn?.(`${HOT_SECTION_NAME}: ctx.systemPrompt unavailable; hot-layer attachment skipped.`);
    return { controller, attached: false };
  }

  const initSnap = controller.loadSnapshot();
  if (config.evidenceDir) {
    try {
      appendTrace(config.evidenceDir, {
        type: 'plugin-loaded',
        at: new Date().toISOString(),
        pid: process.pid,
        pluginVersion: HOT_LAYER_VERSION,
        order: config.hotOrder ?? DEFAULT_HOT_ORDER,
        hasSystemPrompt: Boolean(ctx.systemPrompt),
        tokens: initSnap?.tokens ?? 0,
      });
    } catch {
      // Audit failure must never block plugin startup.
    }
  }

  ctx.systemPrompt.section({
    name: HOT_SECTION_NAME,
    order: config.hotOrder ?? DEFAULT_HOT_ORDER,
    interpolate: false,
    text(context) {
      return controller.renderForContext(ctx, context);
    },
  });

  return { controller, attached: true };
}
