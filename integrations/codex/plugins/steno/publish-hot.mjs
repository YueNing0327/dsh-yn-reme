import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { direct, openRegistry } from './runtime.mjs';
import { bytes, compile, json, keys, load, pools, replace, settings, sha } from './lib/publication.mjs';

const [mode, pinnedConfig, pinnedSource] = process.argv.slice(2);
assert(['--check', '--publish'].includes(mode));
const registry = openRegistry(process.env.STENO_REGISTRY, process.cwd());
assert.equal(sha(JSON.stringify(registry.document)), pinnedConfig);
const { base, live, original, source, receipt, policy } = settings(registry);
assert.equal(sha(bytes(source)), pinnedSource);
assert.equal(sha(bytes(policy.budgetModule)), policy.budgetSHA256);
const { packPools } = await import(pathToFileURL(policy.budgetModule));
const known = json(policy.mapFile).nodes.filter(node => node.file && existsSync(node.file)).map(node => node.id);
const draft = compile(load(original), json(source), new Set(known));
const stage = mkdtempSync(join(base, 'stage-'));
try {
  for (const key of keys) {
    writeFileSync(join(stage, key + '.json'), JSON.stringify(draft[key], null, 2) + '\n', { flag: 'wx', mode: 0o600 });
  }
  const { tokens, skipped, included, text } = packPools(stage);
  assert.equal(skipped.length, 0);
  assert.equal(included.length, draft.rules.length + draft.persona.length);
  assert(Number.isSafeInteger(tokens) && tokens >= 0 && tokens <= registry.owner.hotMaxTokens);
  const next = pools(stage);
  const report = { mode, tokens, count: included.length, hashes: next.map(sha), sha256: sha(text) };
  const previous = existsSync(direct(receipt)) ? bytes(receipt) : null;
  const old = pools(live);
  assert.deepEqual(old.map(sha), previous ? JSON.parse(previous).hashes : policy.baseline);
  if (mode === '--publish') {
    const updated = [];
    const file = index => join(live, keys[index] + '.json');
    try {
      for (const index of keys.keys()) {
        if (next[index].equals(old[index])) continue;
        registry.assertCurrent();
        assert.equal(sha(bytes(source)), pinnedSource);
        replace(file(index), old[index], next[index]);
        updated.push(index);
      }
      assert.equal(packPools(live).text, text);
      assert.deepEqual(pools(live).map(sha), report.hashes);
      registry.assertCurrent();
      assert.equal(sha(bytes(source)), pinnedSource);
      replace(receipt, previous, JSON.stringify(report, null, 2) + '\n');
    } catch (error) {
      for (const index of updated.reverse()) replace(file(index), next[index], old[index]);
      throw error;
    }
  }
} finally { rmSync(stage, { recursive: true, force: true }); }
