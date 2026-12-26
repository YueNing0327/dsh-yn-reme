import { createHash } from 'node:crypto';
import { closeSync, fstatSync, lstatSync, openSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, join } from 'node:path';
import { sanitizeRelativePath } from './client.mjs';
import { direct, normalizeWorkspaceDir } from './space-plan.mjs';
import { acquireLease } from './lease.mjs';

const digest = value => createHash('sha256').update(value).digest('hex');
const unverified = 'Steno write unverified. Check the note before retrying.';
const conflict = 'Steno note differs or is unsafe. Create a new note instead of overwriting.';

export function containsCredential(value) {
  return /-----BEGIN [^-\r\n]*PRIVATE KEY|\b(?:sk-|gh[pousr]_|github_pat_|glpat-|xox[baprs]-|Bearer\s+)[\w.-]{10,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|(?:api[_-]?key|(?:access|refresh|api)[_-]?token|client[_-]?secret|password|密码|密钥|令牌)["']?\s*[:=：]\s*\S+|https?:\/\/[^/\s@:]+:[^/\s@]+@/i.test(value);
}

function noteFrom(args) {
  // Scan raw fields as well as object keys. JSON escaping must not hide credentials.
  const metadata = args.metadata ?? {};
  const values = [...Object.values(args), ...Object.values(metadata).flat()];
  if (containsCredential(JSON.stringify(metadata)) || values.some(v => typeof v === 'string' && containsCredential(v))) {
    throw new Error('Potential credential in note');
  }
  if (values.some(v => typeof v === 'string' && /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\p{Cs}]/u.test(v))) {
    throw new Error('Invalid note');
  }
  const compact = args.title !== undefined || args.summary !== undefined;
  const { title, summary } = args;
  if (compact && (typeof title !== 'string' || !title.trim() || title.length > 120 || /[\r\n\u2028\u2029]/.test(title)
    || typeof summary !== 'string' || !summary.trim() || summary.length > 4096)) throw new Error('Invalid note');
  const content = (compact ? '# ' + title.trim() + '\n\n' + summary.trim() : args.content)
    .replace(/\r\n?/g, '\n').trimEnd();
  const sha256 = digest(content);
  // Preserve the original Codex namespace so an upgrade cannot duplicate existing notes.
  const name = compact ? 'codex-' + sha256 : args.name.trim();
  const description = compact ? title.trim() : args.description.trim();
  if (!name || !description || !content) throw new Error('Invalid note');
  const path = compact ? 'digest/personal/' + name + '.md' : sanitizeRelativePath(args.path, { allowedExtensions: ['md'] });
  return { path, name, description, content, metadata, sha256 };
}

// Compare only the flat scalars and scalar arrays emitted by the server's
// SafeDumper. Do not evaluate tags, anchors, or user-provided YAML.
function sameScalar(raw, expected) {
  if (typeof expected === 'number') return /^-?\d+(\.\d+)?(e[+-]?\d+)?$/i.test(raw) && Number(raw) === expected;
  if (typeof expected === 'boolean') return raw === String(expected);
  if (raw.startsWith("'")) return raw === "'" + expected.replaceAll("'", "''") + "'";
  if (raw.startsWith('"')) {
    // PyYAML may emit astral code points using a non-JSON \UXXXXXXXX escape.
    const json = raw.replace(/\\(?:\\|U[\da-fA-F]{8}|x[\da-fA-F]{2}|[N_LP])/g, code => {
      if (code === '\\\\') return code;
      const point = { N: 0x85, _: 0xa0, L: 0x2028, P: 0x2029 }[code[1]] ?? parseInt(code.slice(2), 16);
      return JSON.stringify(String.fromCodePoint(point)).slice(1, -1);
    });
    return JSON.parse(json) === expected;
  }
  return raw === expected && !/^[!&*#]| #|^(?:true|false|yes|no|on|off|null|~)$/i.test(raw);
}

function sameHeader(header, expected) {
  const fields = new Map(Object.entries(expected));
  // Wrapped lines fold to one space. A blank continuation is a literal newline.
  const lines = header.replace(/([\u2028\u2029])  /g, '$1').split(/\n(?=\S)/).map(row =>
    row.replace(/(\n+)  /g, (_, breaks) => breaks.length === 1 ? ' ' : breaks.slice(1)));
  for (let i = 0; i < lines.length; i++) {
    const pair = /^(?:'([\w-]+)'|([\w-]+)):(?: (.*))?$/s.exec(lines[i]);
    if (!pair) return false;
    const key = pair[1] ?? pair[2];
    if (!fields.has(key)) return false;
    const value = fields.get(key);
    fields.delete(key);
    if (!Array.isArray(value)) {
      if (!sameScalar(pair[3], value)) return false;
    } else if (!value.length) {
      if (pair[3] !== '[]') return false;
    } else {
      if (pair[3] !== undefined) return false;
      for (const item of value) {
        const row = lines[++i];
        if (!row?.startsWith('- ') || !sameScalar(row.slice(2), item)) return false;
      }
    }
  }
  return !fields.size;
}

function matchesNote(raw, { name, description, metadata, content }) {
  const text = raw.replaceAll('\r\n', '\n');
  const end = text.indexOf('\n---\n', 4);
  if (!text.startsWith('---\n') || end < 0 || text.slice(end + 5).replace(/^\n/, '').replace(/\n$/, '') !== content) {
    return false;
  }
  try { return sameHeader(text.slice(4, end), { ...metadata, name, description }); }
  catch { return false; }
}

function readLocal(file, maxBytes) {
  // The server may create a nested directory. Check its nearest existing ancestor first.
  let directory = dirname(direct(file));
  while (directory !== dirname(directory) && !lstatSync(directory, { throwIfNoEntry: false })) {
    directory = dirname(directory);
  }
  normalizeWorkspaceDir(directory);
  const info = lstatSync(file, { throwIfNoEntry: false });
  if (!info) return null;
  if (!info.isFile() || info.nlink !== 1 || info.size > maxBytes) throw new Error(conflict);
  const fd = openSync(file, 'r');
  try {
    const actual = fstatSync(fd);
    if (actual.dev !== info.dev || actual.ino !== info.ino || actual.nlink !== 1 || actual.size !== info.size) {
      throw new Error(conflict);
    }
    return readFileSync(fd, 'utf8');
  } finally { closeSync(fd); }
}

async function withLock(file, run) {
  let ownership;
  try {
    const existing = lstatSync(direct(file), { throwIfNoEntry: false });
    if (existing && (!existing.isFile() || existing.nlink !== 1 || existing.size > 128)) throw new Error('Invalid lock');
    ownership = acquireLease(file);
  } catch { throw new Error('Steno write locked or unsafe. Check before retrying.'); }
  try { return await run(); }
  finally {
    direct(file);
    unlinkSync(ownership());
  }
}

// config is the host's pinned space, never caller-supplied tool arguments.
// The backend is the only writer of Markdown; it still has to enforce O_EXCL.
export async function writeNote(args, { config, client, signal }) {
  if (!config?.id || !isAbsolute(config.dataDir ?? '') || config.enableWriteTools === false) {
    throw new Error('An enabled local Steno space is required');
  }
  const note = noteFrom(args);
  const { path, name, content, description, metadata, sha256 } = note;
  const memory = normalizeWorkspaceDir(config.legacy ? config.dataDir : join(config.dataDir, 'memory'));
  const control = normalizeWorkspaceDir(join(config.dataDir, 'control'));
  if (config.legacy && /^(control|queue|hot)(\/|$)/i.test(path)) throw new Error('Reserved Steno directory');
  const target = join(memory, path);
  const pathKey = digest(process.platform === 'win32' ? path.toLowerCase() : path);
  const marker = join(control, 'steno-content-' + sha256 + '.ref');
  const guard = () => {
    config.assertAvailable?.();
    signal?.throwIfAborted();
    direct(target);
    direct(marker);
  };
  // Protect both aliases of one body and different bodies competing for one path.
  // The receipt contains only a path hash. It cannot select a file or prove success.
  return withLock(join(control, 'codex-' + sha256 + '.lock'), () =>
    withLock(join(control, 'steno-path-' + pathKey + '.lock'), async () => {
      guard();
      const reference = readLocal(marker, 64);
      if (reference !== null && reference !== pathKey) throw new Error('Duplicate Steno content at another path or invalid receipt');
      let local = readLocal(target, 5 * 1024 * 1024);
      const created = local === null;
      let result;
      if (created) {
        if (reference !== null) throw new Error(unverified);
        // A pre-upgrade shorthand note has no receipt yet. An explicit path
        // must not silently circumvent its deterministic content address.
        if (args.path !== undefined && lstatSync(direct(join(memory, 'digest/personal/codex-' + sha256 + '.md')),
          { throwIfNoEntry: false })) throw new Error('Duplicate or unsafe legacy Steno note');
        result = await client.writeFile(path, content, { name, description, metadata, signal });
        if (!result.ok || String(result.answer).includes('was overwritten')) throw new Error(result.error || unverified);
        guard();
        local = readLocal(target, 5 * 1024 * 1024);
      }
      if (local === null || !matchesNote(local, note)) throw new Error(created ? unverified : conflict);
      const loaded = await client.loadFile(path, { signal });
      guard();
      if (!loaded.ok || loaded.path !== path || loaded.content !== local || readLocal(target, 5 * 1024 * 1024) !== local) {
        throw new Error(unverified);
      }
      if (reference === null) writeFileSync(marker, pathKey, { flag: 'wx', mode: 0o600 });
      return {
        scope: config.id, path, name, created, verified: true, acknowledged: true, sha256,
        indexed: result?.metadata?.indexed ?? null, index_skip_reason: result?.metadata?.index_skip_reason ?? null,
      };
    }));
}
