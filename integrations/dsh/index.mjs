/** Published host entry. Settings and memory RPCs are separate capabilities. */
import * as stenoPlugin from './plugins/dsh-steno-plugin/package/index.mjs';
import * as memoryPanel from './plugins/dsh-memory-panel/package/lib/index.js';
import { unwrapVolatile } from './plugins/dsh-steno-plugin/package/lib/config.mjs';

export const name = 'steno-memory';
export const PLUGIN_VERSION = '3.3.0';
export const PACKAGE_NAME = '@yuening0327/dsh-steno-plugin';
export const inject = ['tools', 'sessions'];

function enabled(option, env, fallback) {
  if (typeof option === 'boolean') return option;
  return env == null ? fallback : /^(1|true|yes)$/i.test(env.trim());
}

export async function apply(ctx, options = {}, deps = {}) {
  const env = deps.env ?? process.env;
  const raw = unwrapVolatile(options);
  const registry = await stenoPlugin.mountSpaces(ctx, options, deps);
  if (enabled(raw.enableMemoryPanel, env.STENO_ENABLE_MEMORY_PANEL, true)) {
    try {
      await memoryPanel.apply(ctx, {}, { ...deps, registry });
    } catch (error) {
      ctx.logger?.warn?.('Steno read-only panel unavailable: ' + error.message);
    }
  }
}

export { stenoPlugin, memoryPanel };
export * from './plugins/dsh-steno-plugin/package/index.mjs';
