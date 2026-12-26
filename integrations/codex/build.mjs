import { copyFileSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const integrations = fileURLToPath(new URL('../', import.meta.url));

/** Produce an independently installable marketplace with the current core, never a live symlink. */
export function buildMarketplace(host, destination) {
  if (!destination || !isAbsolute(destination)) throw new Error('Supply a new absolute marketplace directory');
  if (!['codex', 'claude_code'].includes(host)) throw new Error('Unknown host');
  const codex = host === 'codex';
  const source = join(integrations, host);
  const market = codex ? '.agents/plugins/marketplace.json' : '.claude-plugin/marketplace.json';
  const relative = codex ? 'plugins/steno' : 'steno';
  const plugin = join(destination, relative);
  mkdirSync(destination, { mode: 0o700 }); // Fail closed on existing destinations.
  function copy(file, target) {
    mkdirSync(dirname(target), { recursive: true });
    copyFileSync(file, target);
  }
  copy(join(source, market), join(destination, market));
  const files = ['.mcp.json', 'server.mjs', 'skills/steno/SKILL.md'];
  if (codex) {
    files.push('.codex-plugin/plugin.json', 'hooks/hooks.json', 'hooks/inject.cjs', 'publish-hot.mjs',
      'lib/bridge.mjs', 'lib/rules.mjs', 'lib/sessions.mjs', 'lib/publication.mjs');
  } else files.push('.claude-plugin/plugin.json');
  for (const file of files) copy(join(source, relative, file), join(plugin, file));
  const core = join(integrations, 'steno-core');
  for (const file of readdirSync(core).filter(file => file.endsWith('.mjs') || file === 'package.json')) {
    copy(join(core, file), join(plugin, 'core', file));
  }
  const runtime = readFileSync(join(source, relative, 'runtime.mjs'), 'utf8')
    .replaceAll(/(?:\.\.\/)+steno-core\//g, './core/');
  writeFileSync(join(plugin, 'runtime.mjs'), runtime, { flag: 'wx' });
  if (codex) {
    // No cwd override: Codex supplies the workspace, not the installation directory.
    const path = join(plugin, '.mcp.json');
    const connection = JSON.parse(readFileSync(path, 'utf8'));
    connection.mcpServers.steno.command = process.execPath;
    connection.mcpServers.steno.args = [join(plugin, 'server.mjs')];
    writeFileSync(path, JSON.stringify(connection, null, 2) + '\n');
  }
  return plugin;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  console.log(buildMarketplace('codex', process.argv[2]));
}
