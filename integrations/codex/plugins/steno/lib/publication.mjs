import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { existsSync, lstatSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, join } from 'node:path';
import { direct, normalizeWorkspaceDir, ToolFailure } from '../runtime.mjs';

export const keys = ['persona', 'rules'];
export const sha = bytes => createHash('sha256').update(bytes).digest('hex');
export const parse = bytes => JSON.parse(bytes.toString().replace(/^\uFEFF/, ''));
export function bytes(file) {
  assert(isAbsolute(file));
  const info = lstatSync(direct(file));
  assert(info.isFile() && info.nlink === 1);
  return readFileSync(file);
}
export const json = file => parse(bytes(file));
export const pools = dir => keys.map(key => bytes(join(dir, key + '.json')));
export function load(dir) {
  const [persona, rules] = pools(dir).map(parse);
  return { persona, rules };
}

export function settings(registry) {
  const owner = registry.owner;
  const policy = registry.document.codex?.spaces?.[owner.id]?.hotPublisher;
  if (!owner.hotEnabled || !owner.enableHotTool || !owner.enableWriteTools || !policy) {
    throw new ToolFailure('Rule publication is disabled in this workspace.');
  }
  owner.checkHot();
  const live = normalizeWorkspaceDir(owner.hotDir);
  const base = dirname(live);
  const original = normalizeWorkspaceDir(policy.originalDir);
  assert.notEqual(original, live);
  const source = join(base, 'public.json');
  const receipt = join(base, 'release.json');
  const lock = join(base, '.set-rule.lock');
  assert.deepEqual(pools(original).map(sha), policy.baseline);
  return { base, source, receipt, lock, live, original, policy };
}

/** Compare before replacing, including when rolling back; do not undo someone else's edit. */
export function replace(file, expected, next) {
  const temp = file + '.' + randomUUID() + '.tmp';
  writeFileSync(direct(temp), next, { flag: 'wx', mode: 0o600 });
  try {
    if (expected === null ? existsSync(direct(file)) : !bytes(file).equals(expected)) {
      throw new ToolFailure('Hot source changed concurrently.');
    }
    renameSync(temp, file);
  } finally { rmSync(temp, { force: true }); }
}

export function compile(input, catalog, known) {
  const { rules, persona } = structuredClone(input);
  const ids = new Set([...rules, ...persona].map(row => row.id));
  assert.equal(ids.size, rules.length + persona.length);
  assert.equal(catalog.profile.id, 'U1');
  Object.assign(persona.find(person => person.id === 'U1'), catalog.profile);
  assert(!ids.has(catalog.additional.id));
  persona.push(catalog.additional);
  ids.add(catalog.additional.id);
  for (const rule of catalog.additionalRules ?? []) {
    assert(/^R\d+$/.test(rule.id) && !ids.has(rule.id) && rule.scene.trim() && rule.constraint.trim());
    ids.add(rule.id);
    rules.push(structuredClone(rule));
  }
  for (const [id, constraint] of Object.entries(catalog.rules)) rules.find(rule => rule.id === id).constraint = constraint;
  for (const fact of catalog.public) {
    assert(/^P\d\d$/.test(fact.id) && !ids.has(fact.id) && fact.fact.trim() && fact.title.trim());
    ids.add(fact.id);
    assert(fact.sources.length && fact.sources.every(key => known.has(key)));
    assert(fact.people.length && fact.people.every(key => persona.some(row => row.id === key)));
    assert(fact.rules.length && fact.rules.every(key => rules.some(row => row.id === key && key.startsWith('R'))));
    rules.push({
      id: fact.id, priority: 3, scene: '公共记忆 · ' + fact.title, constraint: fact.fact,
      anchor: '关联画像 ' + fact.people.join('/') + '，软规矩 ' + fact.rules.join('/'),
      related: [...fact.people, ...fact.rules],
    });
  }
  return { rules, persona };
}
