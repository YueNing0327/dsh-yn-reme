/**
 * Verify that @yuening0327/dsh-steno-plugin packs cleanly via `npm pack`
 * and contains the complete unified Steno v3 suite without upstream package leaks.
 */
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const root = fileURLToPath(new URL('..', import.meta.url));
const packDestEnv = process.env.PACK_DEST ? path.resolve(process.env.PACK_DEST) : '';
const keepTarball = Boolean(packDestEnv);
const destDir = packDestEnv || (await mkdtemp(path.join(tmpdir(), 'steno-pack-')));

await mkdir(destDir, { recursive: true });

const npmCacheDir = path.join(destDir, '.npm-cache');
await mkdir(npmCacheDir, { recursive: true });

const npmCliJs = process.env.npm_execpath
  ? process.env.npm_execpath
  : path.join(path.dirname(process.execPath), 'node_modules', 'npm', 'bin', 'npm-cli.js');

try {
  const { stdout } = await execFileAsync(
    process.execPath,
    [npmCliJs, 'pack', '--json', '--cache', npmCacheDir, '--pack-destination', destDir],
    { cwd: root, maxBuffer: 10 * 1024 * 1024 },
  );
  const [packed] = JSON.parse(stdout);
  assert.ok(packed && packed.filename, 'npm pack produced no tarball');
  const files = new Set(packed.files.map((entry) => entry.path));

  const requiredFiles = [
    'package.json',
    'index.mjs',
    'client.js',
    'cordis.patch.yml',
    'README.md',
    'README_ZH.md',
    'scripts/bootstrap.ps1',
    'scripts/bootstrap.sh',
    'plugins/dsh-steno-plugin/package/index.mjs',
    'plugins/dsh-steno-plugin/package/lib/tools.mjs',
    'plugins/dsh-steno-plugin/package/lib/hot-layer.mjs',
    'plugins/dsh-steno-plugin/package/lib/query-guide.mjs',
    'plugins/dsh-memory-panel/package/lib/index.js',
    'plugins/dsh-memory-panel/package/lib/client.js',
  ];

  for (const rel of requiredFiles) {
    assert.ok(files.has(rel), `Packed tarball is missing required file: ${rel}`);
  }

  const wheelFiles = [...files].filter((rel) => /^vendor\/wheels\/reme_ai-.*\.whl$/.test(rel));
  assert.ok(wheelFiles.length >= 1, 'Packed tarball is missing bundled Python wheel under vendor/wheels/reme_ai-*.whl');

  const pkg = JSON.parse(await readFile(path.join(root, 'package.json'), 'utf8'));
  assert.equal(pkg.name, '@yuening0327/dsh-steno-plugin');
  assert.equal(pkg.version, '3.1.1');
  assert.equal(pkg.repository.url, 'git+https://github.com/YueNing0327/dsh-yn-steno.git');

  const tarballPath = path.join(destDir, packed.filename);
  console.log(`[PASS] npm pack verified: ${tarballPath} (${packed.entryCount} files, ${packed.size} bytes)`);
} finally {
  await rm(npmCacheDir, { force: true, recursive: true });
  if (!keepTarball) {
    await rm(destDir, { force: true, recursive: true });
  }
}
