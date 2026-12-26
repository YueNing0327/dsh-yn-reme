import { lstatSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { direct, verifyToken } from './space-plan.mjs';
import {
  DEFAULT_FIND_MAX_FILES,
  DEFAULT_FIND_MAX_MATCHES,
  DEFAULT_FIND_MAX_MATCHES_PER_FILE,
  DEFAULT_LIST_LIMIT,
  DEFAULT_MAX_QUERIES,
  DEFAULT_MAX_QUERY_LENGTH,
  validEndpoint,
} from './config.mjs';

export const ALLOWED_TEXT_EXTENSIONS = Object.freeze(['md', 'markdown', 'txt', 'yaml', 'yml', 'json']);
export const ALLOWED_MARKDOWN_EXTENSIONS = Object.freeze(['md']);

export function safeError(error) {
  const raw = error instanceof Error ? error.message : String(error ?? 'unknown error');
  if (error?.syscall) return 'Local Steno file unavailable or unsafe';
  if (error instanceof SyntaxError) return 'Invalid Steno response or file';
  return raw.replace(/(https?:\/\/)([^/\s@]+)@/gi, '$1[redacted]@');
}

/**
 * Validate and normalize a workspace-relative path.
 * Strictly blocks absolute paths, drive letters, home prefixes, traversal (`..`), and disallowed extensions.
 */
export function sanitizeRelativePath(
  rawPath,
  { allowEmpty = false, allowedExtensions = null } = {},
) {
  if (rawPath === undefined || rawPath === null) {
    if (allowEmpty) return '';
    throw new TypeError('path is required');
  }
  if (typeof rawPath !== 'string') {
    throw new TypeError('path must be a string');
  }
  const trimmed = rawPath.trim();
  if (!trimmed) {
    if (allowEmpty) return '';
    throw new TypeError('path cannot be empty');
  }
  if (/\p{Cc}/u.test(trimmed)) {
    throw new TypeError('path contains invalid control characters');
  }
  if (
    trimmed.startsWith('/') ||
    trimmed.startsWith('\\') ||
    trimmed.startsWith('~') ||
    /^[A-Za-z]:/.test(trimmed)
  ) {
    throw new TypeError('path must be workspace-relative (absolute paths are forbidden)');
  }

  const normalized = trimmed.replaceAll('\\', '/').replace(/\/+/g, '/').replace(/\/$/, '');
  const segments = normalized.split('/');
  for (const seg of segments) {
    if (!seg || seg === '.' || seg === '..' || /[. ]$|[:<>"|?*]|^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(seg)) {
      throw new TypeError('path traversal segments ("." or "..") are forbidden');
    }
  }

  if (Array.isArray(allowedExtensions) && allowedExtensions.length > 0) {
    const last = segments[segments.length - 1];
    const dot = last.lastIndexOf('.');
    const ext = dot > 0 ? last.slice(dot + 1).toLowerCase() : '';
    if (!ext || !allowedExtensions.includes(ext)) {
      throw new TypeError(`unsupported file extension: allowed [${allowedExtensions.join(', ')}]`);
    }
  }

  return normalized;
}

/**
 * Normalize primary query + optional supplementary queries.
 * - Always preserves trimmed primary query as q_0.
 * - Deduplicates supplementary sub-queries (exact match after trim, preserving order).
 * - Enforces bounded maxQueries and maxQueryLength.
 */
export function normalizeQueries(
  primaryQuery,
  extraQueries,
  { maxQueries = DEFAULT_MAX_QUERIES, maxQueryLength = DEFAULT_MAX_QUERY_LENGTH } = {},
) {
  if (typeof primaryQuery !== 'string') {
    throw new TypeError('query must be a non-empty string');
  }
  const q0 = primaryQuery.trim().slice(0, maxQueryLength);
  if (!q0) {
    throw new TypeError('query cannot be empty');
  }

  const limit = Math.min(DEFAULT_MAX_QUERIES, Math.max(1, Math.round(Number(maxQueries) || DEFAULT_MAX_QUERIES)));
  const seen = new Set([q0]);
  const queries = [q0];

  if (Array.isArray(extraQueries)) {
    for (const item of extraQueries) {
      if (queries.length >= limit) break;
      if (typeof item !== 'string') continue;
      const cleaned = item.trim().slice(0, maxQueryLength);
      if (!cleaned || seen.has(cleaned)) continue;
      seen.add(cleaned);
      queries.push(cleaned);
    }
  }

  return {
    query: q0,
    queries,
    isMulti: queries.length >= 2,
  };
}

export function buildSearchPayload(query, options = {}) {
  const normalized = normalizeQueries(query, options.queries, {
    maxQueries: options.maxQueries ?? DEFAULT_MAX_QUERIES,
    maxQueryLength: options.maxQueryLength ?? DEFAULT_MAX_QUERY_LENGTH,
  });

  const payload = {
    query: normalized.query,
    limit: options.limit,
    min_score: options.minScore ?? 0,
  };

  if (normalized.isMulti) {
    payload.queries = normalized.queries;
  }

  return { payload, normalized };
}

function resolveAuthHeaders(config) {
  const headers = { 'Content-Type': 'application/json' };
  if (config.authToken) {
    headers.Authorization = `Bearer ${config.authToken}`;
    return headers;
  }
  if (config.tokenFile) {
    const token = config.tokenDigest ? verifyToken(config) : readFileSync(config.tokenFile, 'utf8').trim();
    if (!token) throw new Error('Missing instance token');
    headers[config.tokenHeader || 'X-ReMe-API-Token'] = token;
  }
  return headers;
}

// For local libraries the same containment rule applies to reads and writes.
// Server-side path validation and authorization are still required.
function checkLocalPath(config, path) {
  if (!config.dataDir) return;
  if (config.legacy && /^(control|queue|hot)(\/|$)/i.test(path)) throw new Error('Reserved Steno directory');
  const root = config.legacy ? config.dataDir : join(config.dataDir, 'memory');
  const info = lstatSync(direct(join(root, path)), { throwIfNoEntry: false });
  if (info?.isFile() && info.nlink !== 1) throw new Error('Invalid linked Steno file');
}

export class StenoClient {
  constructor(configSource, { fetchImpl = globalThis.fetch } = {}) {
    this.configSource = typeof configSource === 'function' ? configSource : () => configSource;
    this.fetchImpl = fetchImpl;
  }

  async search(query, options = {}) {
    const config = this.configSource();
    const { payload, normalized } = buildSearchPayload(query, {
      queries: options.queries,
      limit: options.limit ?? config.searchLimit,
      minScore: Math.max(0, Number(options.minScore) || 0),
      maxQueries: config.maxQueries,
      maxQueryLength: config.maxQueryLength,
    });

    const response = await this.request('search', payload, config, config.requestTimeoutMs, options.signal);
    return {
      ...response,
      queries: normalized.queries,
      multiQuery: normalized.isMulti,
    };
  }

  async listFiles(path = '', options = {}) {
    const config = this.configSource();
    const safePath = sanitizeRelativePath(path, { allowEmpty: true });
    const limit = Math.max(1, Math.min(500, Math.round(Number(options.limit) || config.listLimit || DEFAULT_LIST_LIMIT)));
    const payload = {
      path: safePath,
      recursive: Boolean(options.recursive ?? true),
      limit,
    };
    if (options.sortBy === 'mtime') {
      payload.sort_by = 'mtime';
    }
    if (Array.isArray(options.extensions) && options.extensions.length > 0) {
      payload.extensions = options.extensions
        .map(ext => String(ext || '').trim().toLowerCase().replace(/^\./, ''))
        .filter(Boolean);
    } else {
      payload.extensions = [...ALLOWED_TEXT_EXTENSIONS];
    }

    checkLocalPath(config, safePath);
    const response = await this.request('list', payload, config, config.requestTimeoutMs, options.signal);
    checkLocalPath(config, safePath);
    const items = Array.isArray(response.metadata?.items)
      ? response.metadata.items.filter(item => typeof item === 'string' &&
          !(config.legacy && /^(control|queue|hot)[\\/]/i.test(item)))
      : [];
    return {
      ...response,
      files: items,
      limited: items.length >= limit,
    };
  }

  async loadFile(path, options = {}) {
    const config = this.configSource();
    const safePath = sanitizeRelativePath(path, {
      allowEmpty: false,
      allowedExtensions: ALLOWED_TEXT_EXTENSIONS,
    });
    checkLocalPath(config, safePath);
    const response = await this.request('load', { path: safePath }, config, config.requestTimeoutMs, options.signal);
    checkLocalPath(config, safePath);
    return {
      ...response,
      content: response.ok ? String(response.answer ?? '') : undefined,
      path: typeof response.metadata?.path === 'string' ? response.metadata.path : safePath,
      mtime: typeof response.metadata?.mtime === 'string' ? response.metadata.mtime : undefined,
      size: typeof response.metadata?.size === 'number' ? response.metadata.size : undefined,
    };
  }

  /**
   * Literal keyword search over workspace summary/note files.
   * Strictly read-only: built solely on POST /list + POST /load (never calls /search or memory packing).
   */
  async findInFiles(keyword, options = {}) {
    const config = this.configSource();
    if (typeof keyword !== 'string' || !keyword.trim()) {
      throw new TypeError('keyword must be a non-empty string');
    }
    const needle = keyword.trim();
    const caseSensitive = Boolean(options.caseSensitive);
    const needleCmp = caseSensitive ? needle : needle.toLowerCase();

    const safePath = sanitizeRelativePath(options.path ?? '', { allowEmpty: true });
    const maxFiles = Math.max(
      1,
      Math.min(200, Math.round(Number(options.maxFiles) || config.findMaxFiles || DEFAULT_FIND_MAX_FILES)),
    );
    const maxMatches = Math.max(
      1,
      Math.min(100, Math.round(Number(options.maxMatches) || config.findMaxMatches || DEFAULT_FIND_MAX_MATCHES)),
    );
    const maxMatchesPerFile = Math.max(
      1,
      Math.min(
        20,
        Math.round(
          Number(options.maxMatchesPerFile) ||
            config.findMaxMatchesPerFile ||
            DEFAULT_FIND_MAX_MATCHES_PER_FILE,
        ),
      ),
    );

    const listRes = await this.listFiles(safePath, {
      recursive: true,
      sortBy: 'mtime',
      limit: maxFiles,
      signal: options.signal,
    });
    if (!listRes.ok) {
      return {
        ok: false,
        status: listRes.status,
        error: listRes.error || 'failed to list files',
        matches: [],
        scannedFiles: 0,
        truncated: false,
      };
    }

    const matches = [];
    let scannedFiles = 0;
    let truncated = Boolean(listRes.limited);

    const clipLine = text => {
      const s = String(text ?? '');
      if (s.length <= 240) return s;
      const cmp = caseSensitive ? s : s.toLowerCase();
      const idx = cmp.indexOf(needleCmp);
      if (idx < 0) return s.slice(0, 240) + '...';
      const start = Math.max(0, idx - 80);
      const end = Math.min(s.length, idx + needle.length + 120);
      return `${start > 0 ? '...' : ''}${s.slice(start, end)}${end < s.length ? '...' : ''}`;
    };

    for (const rawFile of listRes.files) {
      if (matches.length >= maxMatches) {
        truncated = true;
        break;
      }
      let safeFile;
      try {
        safeFile = sanitizeRelativePath(rawFile, {
          allowEmpty: false,
          allowedExtensions: ALLOWED_TEXT_EXTENSIONS,
        });
      } catch {
        continue;
      }

      const loadRes = await this.loadFile(safeFile, { signal: options.signal });
      scannedFiles += 1;
      if (!loadRes.ok) return { ...loadRes, matches: [], scannedFiles, truncated: false };
      if (typeof loadRes.content !== 'string') continue;

      const lines = loadRes.content.split(/\r?\n/);
      let fileMatches = 0;
      for (let i = 0; i < lines.length; i += 1) {
        const lineText = lines[i];
        const haystack = caseSensitive ? lineText : lineText.toLowerCase();
        if (!haystack.includes(needleCmp)) continue;

        const contextLines = [];
        if (i > 0 && lines[i - 1].trim()) {
          contextLines.push(`  L${i} | ${clipLine(lines[i - 1])}`);
        }
        contextLines.push(`> L${i + 1} | ${clipLine(lineText)}`);
        if (i + 1 < lines.length && lines[i + 1].trim()) {
          contextLines.push(`  L${i + 2} | ${clipLine(lines[i + 1])}`);
        }

        matches.push({
          path: loadRes.path || safeFile,
          line: i + 1,
          snippet: contextLines.join('\n'),
        });
        fileMatches += 1;

        if (matches.length >= maxMatches) {
          truncated = true;
          break;
        }
        if (fileMatches >= maxMatchesPerFile) {
          truncated = true;
          break;
        }
      }
    }

    return {
      ok: true,
      status: 200,
      error: '',
      keyword: needle,
      path: safePath,
      scannedFiles,
      truncated,
      matches,
    };
  }

  /**
   * Create-only markdown summary writer.
   * Always invokes server-enforced POST /write_create_only; never overwrites existing files.
   */
  async writeFile(path, content, options = {}) {
    const config = this.configSource();
    if (typeof content !== 'string') {
      throw new TypeError('content must be a string');
    }

    const name = typeof options.name === 'string' ? options.name.trim() : '';
    const description = typeof options.description === 'string' ? options.description.trim() : '';
    if (!name || !description) {
      throw new TypeError('name and description are required for create-only markdown summary writes');
    }

    const safePath = sanitizeRelativePath(path, {
      allowEmpty: false,
      allowedExtensions: ALLOWED_MARKDOWN_EXTENSIONS,
    });

    const payload = {
      path: safePath,
      name,
      description,
      content,
    };
    if (options.metadata && typeof options.metadata === 'object' && !Array.isArray(options.metadata)) {
      payload.metadata = options.metadata;
    }
    return this.request('write_create_only', payload, config, config.requestTimeoutMs, options.signal);
  }

  async request(job, payload, config, timeoutMs, externalSignal) {
    const prefix = config.id ? 'Steno [' + config.id + '] ' : '';
    if (typeof this.fetchImpl !== 'function') {
      return { ok: false, status: 0, answer: '', metadata: {}, error: 'fetch implementation unavailable' };
    }
    if (!validEndpoint(config.endpoint)) {
      return { ok: false, status: 0, answer: '', metadata: {}, error: 'Invalid Steno endpoint' };
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs ?? 90000);
    const signal = externalSignal
      ? AbortSignal.any([externalSignal, controller.signal])
      : controller.signal;

    try {
      config.assertAvailable?.();
      const response = await this.fetchImpl(`${config.endpoint}/${job}`, {
        method: 'POST',
        redirect: 'error',
        headers: resolveAuthHeaders(config),
        body: JSON.stringify(payload),
        signal,
      });
      const body = await response.json().catch(() => null);
      config.assertAvailable?.();
      const ok = Boolean(response.ok && body && (config.id && !config.legacy ? body.success === true : body.success !== false));
      config.observeStatus?.(response.status, ok);
      return {
        ok,
        status: response.status,
        answer: body?.answer ?? '',
        metadata: body?.metadata ?? {},
        error: ok ? '' : prefix + 'HTTP ' + response.status + ': ' + safeError(body?.answer || body?.detail || 'invalid response'),
      };
    } catch (error) {
      if (!externalSignal?.aborted) config.observeStatus?.(0, false);
      return {
        ok: false,
        status: 0,
        answer: '',
        metadata: {},
        error: prefix + (controller.signal.aborted ? 'request timed out' : safeError(error)),
      };
    } finally {
      clearTimeout(timer);
    }
  }
}
