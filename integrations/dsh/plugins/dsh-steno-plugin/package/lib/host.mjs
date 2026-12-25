import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export async function resolveDefineTool() {
  try {
    const mod = await import('@deepseek-ai/dsh-tools');
    if (typeof mod.defineTool === 'function') return mod.defineTool;
  } catch (error) {
    if (error?.code === 'ERR_MODULE_NOT_FOUND' && process.resourcesPath) {
      try {
        const asarPath = join(
          process.resourcesPath,
          'app.asar/dsh/node_modules/@deepseek-ai/dsh-tools/lib/index.js',
        );
        const mod = await import(pathToFileURL(asarPath).href);
        if (typeof mod.defineTool === 'function') return mod.defineTool;
      } catch {
        // Fall through to passthrough definition helper.
      }
    }
  }
  return definition => definition;
}
