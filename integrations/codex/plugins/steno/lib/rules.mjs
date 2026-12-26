import { execFileSync } from 'node:child_process';
import { mkdirSync, rmdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { containsCredential, direct, ToolFailure } from '../runtime.mjs';
import { bytes, compile, load, parse, replace, settings, sha } from './publication.mjs';

const publisher = fileURLToPath(new URL('../publish-hot.mjs', import.meta.url));
function field(value) {
  if (/[\p{Cc}\p{Cf}\u2028\u2029]/u.test(value) || containsCredential(value)) {
    throw new ToolFailure('Use a short single line without credentials.');
  }
  return value.trim();
}

export function setRule(args, { registry, file, cwd }) {
  const { previous } = args;
  let { id } = args;
  const scene = field(args.scene);
  const constraint = field(args.constraint);
  if ((id === undefined) !== (previous === undefined)) throw new ToolFailure('Updates require both id and previous.');
  const { lock, source, live, original } = settings(registry);
  mkdirSync(direct(lock), { mode: 0o700 }); // Shared with other compatible publishers.
  try {
    const before = bytes(source);
    const catalog = parse(before);
    const additions = catalog.additionalRules ??= [];
    const initial = load(original);
    const refs = new Set(catalog.public.flatMap(fact => fact.sources));
    const current = load(live);
    if (!isDeepStrictEqual(compile(initial, catalog, refs), current)) {
      throw new ToolFailure('Unpublished hot changes. Reconcile before editing.');
    }
    const rules = current.rules.filter(row => !row.related);
    const same = rules.find(rule => rule.scene === scene && rule.constraint === constraint);
    const result = (action, key) => ({ scope: registry.owner.id, action, id: key, scene, constraint });
    const anchor = '用户明确约定，' + new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    const creating = id === undefined;
    if (creating) {
      if (same) return result('unchanged', same.id);
      id = 'R' + (Math.max(31, ...rules.map(rule => Number(rule.id.slice(1)))) + 1);
      additions.push({ id, priority: 1, scene, constraint, anchor });
    } else {
      const target = additions.find(rule => rule.id === id);
      if (!target || target.constraint !== previous) throw new ToolFailure('Rule is protected, unknown or changed.');
      if (same?.id === id) return result('unchanged', id);
      if (same) throw new ToolFailure('Duplicate of ' + same.id);
      Object.assign(target, { scene, constraint, anchor });
    }
    const expected = compile(initial, catalog, refs);
    const next = Buffer.from(JSON.stringify(catalog, null, 2) + '\n');
    registry.assertCurrent();
    replace(source, before, next);
    try {
      for (const mode of ['--check', '--publish']) {
        registry.assertCurrent();
        if (!bytes(source).equals(next)) throw new ToolFailure('Hot source changed concurrently.');
        try {
          execFileSync(process.execPath, [publisher, mode, sha(JSON.stringify(registry.document)), sha(next)], {
            cwd, windowsHide: true, stdio: 'pipe', env: { ...process.env, STENO_REGISTRY: file },
          });
        } catch {
          throw new ToolFailure('Hot publication ' + mode + ' failed. Check links, budget and release hashes.');
        }
      }
    } catch (error) {
      if (isDeepStrictEqual(load(live), current)) replace(source, next, before);
      throw error;
    }
    if (!isDeepStrictEqual(load(live), expected) || !bytes(source).equals(next)) {
      throw new ToolFailure('Unexpected published rules. Verify the pool before retrying.');
    }
    return result(creating ? 'created' : 'updated', id);
  } finally { rmdirSync(lock); }
}
