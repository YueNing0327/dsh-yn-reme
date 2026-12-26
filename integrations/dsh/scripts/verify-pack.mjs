/**
 * Verify that @yuening0327/dsh-steno-plugin packs cleanly via `npm pack`
 * and contains the complete unified Steno v3 suite without upstream package leaks.
 */
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, mkdtemp, readFile, readdir, rm } from 'node:fs/promises';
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

const staging = await mkdtemp(path.join(destDir, 'check-'));
const npmCacheDir = path.join(staging, '.npm-cache');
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

  const tarballPath = path.join(destDir, packed.filename);
  const unpacked = path.join(staging, 'package');
  await execFileAsync('tar', ['-xzf', tarballPath, '-C', staging], { windowsHide: true });
  const source = path.resolve(root, '../steno-core');
  const bundle = 'plugins/dsh-steno-plugin/package/client-core/';
  const runtime = (await readdir(source)).filter(name => name.endsWith('.mjs') || name === 'package.json');
  for (const name of runtime) {
    assert.ok(files.has(bundle + name), 'Missing ' + name);
    assert.deepEqual(await readFile(path.join(unpacked, bundle, name)), await readFile(path.join(source, name)));
  }
  assert.equal([...files].filter(f => f.startsWith(bundle)).length, runtime.length);
  await execFileAsync(process.execPath, ['--input-type=module', '-e', [
    "import {PLUGIN_VERSION} from './index.mjs';",
    "if (PLUGIN_VERSION !== '3.2.0') process.exit(1);",
  ].join(' ')], { cwd: unpacked, windowsHide: true });
  console.log('[PASS] offline import + byte-identical bundled client core: ' + runtime.length + ' files');

  const requiredFiles = [
    'scripts/stage-core.mjs',
    'plugins/dsh-steno-plugin/package/lib/core.mjs',
    'package.json',
    'index.mjs',
    'client.js',
    'cordis.patch.yml',
    'README.md',
    'README_ZH.md',
    'scripts/bootstrap.ps1',
    'scripts/bootstrap.sh',
    'scripts/migrate-spaces.mjs',
    'docs/spaces.md',
    'docs/spaces-migration.example.json',
    'docs/spaces-migration.md',
    ...['space-registry.mjs', 'space-plan.mjs', 'lease.mjs', 'schema.mjs', 'config.mjs', 'client.mjs',
      'workspace-host.mjs', 'workspace-state.mjs', 'workspace-view.mjs', 'workspace-gateway.mjs',
      'host-model.mjs', 'host-model-bridge.mjs', 'backend.mjs', 'managed_backend.py', 'managed_runtime.py', 'auto-memory.mjs', 'auto-memory-queue.mjs']
      .map(name => 'plugins/dsh-steno-plugin/package/lib/' + name),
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
  assert.equal(wheelFiles.length, 1, 'Bundle exactly one reme_ai wheel');
  // The outer archive is not enough: check all sources embedded inside the wheel too.
  const python = process.env.STENO_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const { stdout: count } = await execFileAsync(python, ['-I', '-B', '-X', 'utf8', '-c', String.raw`
import re, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as wheel:
    for name in wheel.namelist():
        data = wheel.read(name)
        if data.startswith(b'\xef\xbb\xbf') or re.search(rb'(?<![A-Za-z])(?:F:[\\/]|C:[\\/]Users[\\/]1\b)', data, re.I):
            raise ValueError('BOM or machine-local path in ' + name)
    print(len(wheel.namelist()))
`, path.join(unpacked, wheelFiles[0])], { windowsHide: true });
  console.log('[PASS] wheel hygiene: ' + count.trim() + ' entries');

  const pkg = JSON.parse(await readFile(path.join(unpacked, 'package.json'), 'utf8'));
  assert.equal(pkg.name, '@yuening0327/dsh-steno-plugin');
  assert.equal(pkg.version, '3.2.0');
  assert.equal(pkg.repository.url, 'git+https://github.com/YueNing0327/dsh-yn-steno.git');
  for (const file of files) {
    assert.doesNotMatch(file, /(?:^|\/)(?:instance-token|\.env|\.venv|__pycache__|node_modules)(?:$|\/)/);
    if (!/\.(?:m?js|md|json|ya?ml|py|ps1|sh)$/i.test(file)) continue;
    const content = await readFile(path.join(unpacked, file), 'utf8');
    assert.ok(!content.startsWith('\uFEFF'), 'UTF-8 BOM: ' + file);
    assert.doesNotMatch(content, /(?:^|[^A-Za-z])(?:[Ff]:[\\/]|C:[\\/]Users[\\/]1\b)/, file);
    if (file.endsWith('package.json')) {
      for (const [peer, range] of Object.entries(JSON.parse(content).peerDependencies ?? {})) {
        if (peer.startsWith('@deepseek-ai/')) assert.equal(range, '*', peer);
      }
    }
  }
  const client = await readFile(path.join(unpacked, 'client.js'), 'utf8');
  assert.match(client, /plugins\.row\.config/);
  assert.match(client, /registerSpaceSettings/);

  console.log(`[PASS] npm pack verified: ${tarballPath} (${packed.entryCount} files, ${packed.size} bytes)`);
} finally {
  await rm(staging, { force: true, recursive: true });
  if (!keepTarball) {
    await rm(destDir, { force: true, recursive: true });
  }
}
