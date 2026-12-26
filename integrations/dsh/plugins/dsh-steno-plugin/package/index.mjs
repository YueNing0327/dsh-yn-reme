import { ensureDefaultDirs, resolveConfig } from './lib/config.mjs';
import { Config, schema, CONFIG_JSON_SCHEMA } from './lib/schema.mjs';
import { StenoClient, normalizeQueries, buildSearchPayload, sanitizeRelativePath } from './lib/client.mjs';
import { attachHotLayer, createHotLayerController, packHotLayer, HOT_SECTION_NAME, HOT_LAYER_VERSION } from './lib/hot-layer.mjs';
import { attachQueryGuide, buildQueryGuidePrompt, buildSearchToolDescription, QUERY_GUIDE_SECTION_NAME, QUERY_GUIDE_VERSION } from './lib/query-guide.mjs';
import {
  registerStenoTools,
  TOOL_STENO_FIND,
  TOOL_STENO_HOT,
  TOOL_STENO_LIST,
  TOOL_STENO_LOAD,
  TOOL_STENO_SEARCH,
  TOOL_STENO_WRITE,
} from './lib/tools.mjs';
import { resolveDefineTool } from './lib/host.mjs';

export const name = 'steno-memory';
export const PLUGIN_VERSION = '3.1.1';
export const inject = {
  tools: { required: true },
  systemPrompt: { required: false },
  agents: { required: false },
  sessions: { required: false },
  agentPresets: { required: false },
};

function readCtxBaseDir(ctx) {
  try {
    if (typeof ctx?.get === 'function') {
      const fromGet = ctx.get('baseDir');
      if (typeof fromGet === 'string' && fromGet.trim()) return fromGet.trim();
    }
    if (typeof ctx?.baseDir === 'string' && ctx.baseDir.trim()) return ctx.baseDir.trim();
  } catch {
    // Cordis 4.x strict proxy throws on uninjected property access
  }
  return undefined;
}

export async function apply(ctx, options = {}, deps = {}) {
  const runtime = {
    baseDir: deps.baseDir ?? readCtxBaseDir(ctx),
    homeDir: deps.homeDir,
  };
  const env = deps.env ?? process.env;
  let config = resolveConfig(options, env, runtime);
  const current = () => config;

  // Out-of-the-box first-run initialization (creates empty rules.json/persona.json when needed)
  const initResult = ensureDefaultDirs(config, ctx.logger);

  const client = deps.client ?? new StenoClient(current, { fetchImpl: deps.fetchImpl ?? globalThis.fetch });
  const defineTool = deps.defineTool ?? (await resolveDefineTool());

  const guide = attachQueryGuide(ctx, current);
  const hot = attachHotLayer(ctx, current);

  const register = () =>
    registerStenoTools(ctx, {
      client,
      configSource: current,
      hotController: hot.controller,
      defineTool,
    });

  if (typeof ctx.effect === 'function') {
    ctx.effect(register, 'stenoMemory.tools()');
  } else {
    register();
  }

  if (typeof ctx.on === 'function') {
    ctx.on('loader/volatile-update', () => {
      try {
        config = resolveConfig(options, env, runtime);
        ensureDefaultDirs(config, ctx.logger);
      } catch (error) {
        ctx.logger?.error?.(`steno-memory: volatile config update rejected: ${error.message}`);
      }
    });
  }

  const activeTools = [TOOL_STENO_SEARCH, TOOL_STENO_FIND, TOOL_STENO_LIST, TOOL_STENO_LOAD];
  if (config.enableWriteTools) activeTools.push(TOOL_STENO_WRITE);
  if (config.enableHotTool) activeTools.push(TOOL_STENO_HOT);

  if (typeof ctx.provide === 'function') {
    ctx.provide('stenoMemory', {
      version: PLUGIN_VERSION,
      tools: activeTools,
      client,
      hot: hot.controller,
      guideAttached: guide.attached,
      initializedDirs: initResult,
      getConfig: current,
    });
  }

  ctx.logger?.info?.(
    `steno-memory ${PLUGIN_VERSION} ready (endpoint=${config.endpoint}, hotAttached=${hot.attached}, guideAttached=${guide.attached}, tools=${activeTools.join(',')})`,
  );
}

export {
  Config,
  schema,
  CONFIG_JSON_SCHEMA,
  resolveConfig,
  ensureDefaultDirs,
  StenoClient,
  normalizeQueries,
  buildSearchPayload,
  sanitizeRelativePath,
  attachHotLayer,
  createHotLayerController,
  packHotLayer,
  HOT_SECTION_NAME,
  HOT_LAYER_VERSION,
  attachQueryGuide,
  buildQueryGuidePrompt,
  buildSearchToolDescription,
  QUERY_GUIDE_SECTION_NAME,
  QUERY_GUIDE_VERSION,
  registerStenoTools,
  TOOL_STENO_SEARCH,
  TOOL_STENO_FIND,
  TOOL_STENO_LIST,
  TOOL_STENO_LOAD,
  TOOL_STENO_WRITE,
  TOOL_STENO_HOT,
};
