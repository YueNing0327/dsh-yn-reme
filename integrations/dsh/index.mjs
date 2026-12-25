/**
 * Unified Host entry for @yuening0327/dsh-steno-plugin (Steno v3.1.0).
 *
 * Delivers the complete Steno v3 DeepSeek Harness suite from a single installable package:
 *   1. Steno v3 memory tools (steno_search, steno_find, steno_list, steno_load,
 *      steno_write [create-only], steno_hot), hot-layer attachment (order 10300),
 *      and query-guide (in steno_search description by default).
 *   2. Merged read-only 5-space memory sidebar RPC gateway (remePanel/*) when
 *      enableMemoryPanel !== false (default true), strictly read-only.
 *   3. Optional legacy `reme_search` compatibility alias ONLY when explicitly opted in
 *      (enableLegacyRemeAlias: true or STENO_ENABLE_LEGACY_REME_ALIAS=1), never
 *      duplicating steno_search or overwriting an existing tool of the same name.
 */
import * as stenoPlugin from './plugins/dsh-steno-plugin/package/index.mjs';
import * as memoryPanel from './plugins/dsh-memory-panel/package/lib/index.js';
import { resolveDefineTool } from './plugins/dsh-steno-plugin/package/lib/host.mjs';

export const name = 'steno-memory';
export const PLUGIN_VERSION = '3.1.0';
export const PACKAGE_NAME = '@yuening0327/dsh-steno-plugin';
export const inject = {
  required: ['tools'],
  optional: ['systemPrompt', 'agents', 'sessions', 'agentPresets'],
};

function readBool(value, envValue, fallback) {
  if (typeof value === 'boolean') return value;
  if (typeof envValue === 'string') {
    const lower = envValue.trim().toLowerCase();
    if (lower === '1' || lower === 'true' || lower === 'yes') return true;
    if (lower === '0' || lower === 'false' || lower === 'no') return false;
  }
  return fallback;
}

function unwrapVolatile(options = {}) {
  const out = {};
  for (const [key, value] of Object.entries(options || {})) {
    if (value !== null && typeof value === 'object' && typeof value.get === 'function') {
      out[key] = value.get();
    } else {
      out[key] = value;
    }
  }
  return out;
}

function hasExistingTool(ctx, toolName) {
  const tools = ctx?.tools;
  if (!tools) return false;
  if (typeof tools.has === 'function') return Boolean(tools.has(toolName));
  if (typeof tools.get === 'function') return Boolean(tools.get(toolName));
  if (tools.registry instanceof Map) return tools.registry.has(toolName);
  return false;
}

function registerLegacyRemeSearchAlias(ctx, { client, getConfig, defineTool }) {
  const legacyName = 'reme_search';
  if (hasExistingTool(ctx, legacyName)) {
    ctx.logger?.info?.(
      `steno-memory: skipping legacy alias "${legacyName}" because a tool with that name is already registered`,
    );
    return () => {};
  }
  return ctx.tools.register(
    defineTool({
      name: legacyName,
      description:
        'Legacy compatibility alias forwarding to steno_search (Steno v3 semantic memory recall with 4,500-token packing). Prefer calling steno_search directly.',
      parameters: {
        query: {
          type: 'string',
          required: true,
          description: 'Focused memory search query.',
        },
        queries: {
          type: 'array',
          items: { type: 'string' },
          description: 'Optional supplementary sub-queries forwarded to Steno v3.',
        },
        limit: {
          type: 'integer',
          description: 'Maximum results, from 1 to 50.',
        },
        min_score: {
          type: 'number',
          description: 'Minimum score threshold; normally leave at 0.',
        },
      },
      async execute(args = {}, exec = {}) {
        const config = getConfig();
        if (config.rootAgentsOnly && exec?.agent?.session?.header?.origin === 'subagent') {
          return 'Steno search skipped: rootAgentsOnly is enabled.';
        }
        const primary = typeof args.query === 'string' ? args.query.trim() : '';
        if (!primary) return 'Error: query cannot be empty.';
        const rawLimit = Math.round(Number(args.limit));
        const limit = Number.isFinite(rawLimit)
          ? Math.max(1, Math.min(50, rawLimit))
          : config.searchLimit;
        const result = await client.search(primary, {
          queries: Array.isArray(args.queries) ? args.queries : undefined,
          limit,
          minScore: Math.max(0, Number(args.min_score) || 0),
          signal: exec?.signal,
        });
        if (!result.ok) {
          return `Steno search failed: ${result.error || 'unknown error'}`;
        }
        const answer =
          typeof result.answer === 'string'
            ? result.answer.trim()
            : JSON.stringify(result.answer, null, 2);
        return answer || 'No relevant memory found.';
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      presentCall: (args) => ({
        card: 'generic',
        kind: 'read',
        title: `Steno search (legacy alias): ${args?.query ?? ''}`,
        rawInput: args,
      }),
    }),
  );
}

export async function apply(ctx, options = {}, deps = {}) {
  const env = deps.env ?? process.env;
  const raw = unwrapVolatile(options);

  // 1. Mount core Steno v3 6-tool plugin + hot-layer + query-guide
  await stenoPlugin.apply(ctx, options, deps);

  // 2. Optionally mount merged read-only 5-space memory panel RPC gateway (default ON)
  const enableMemoryPanel = readBool(
    raw.enableMemoryPanel,
    env.STENO_ENABLE_MEMORY_PANEL,
    true,
  );
  if (enableMemoryPanel && typeof memoryPanel.apply === 'function') {
    const panelConfig = {
      routerFile: typeof raw.routerFile === 'string' ? raw.routerFile : '',
      hotDir: typeof raw.hotDir === 'string' ? raw.hotDir : '',
    };
    try {
      await memoryPanel.apply(ctx, panelConfig, {
        env,
        homeDir: deps.homeDir,
        baseDir: deps.baseDir ?? ctx?.baseDir,
      });
    } catch (error) {
      ctx.logger?.warn?.(
        `steno-memory: read-only memory panel gateway skipped (${error?.message || error})`,
      );
    }
  }

  // 3. Optional legacy `reme_search` compatibility alias (default OFF; never duplicates)
  const enableLegacyRemeAlias = readBool(
    raw.enableLegacyRemeAlias,
    env.STENO_ENABLE_LEGACY_REME_ALIAS,
    false,
  );
  if (enableLegacyRemeAlias) {
    const runtime = {
      baseDir: deps.baseDir ?? ctx?.baseDir,
      homeDir: deps.homeDir,
    };
    const getConfig = () => stenoPlugin.resolveConfig(options, env, runtime);
    const client =
      deps.client ??
      new stenoPlugin.StenoClient(getConfig, {
        fetchImpl: deps.fetchImpl ?? globalThis.fetch,
      });
    const defineTool = deps.defineTool ?? (await resolveDefineTool());
    const registerAlias = () =>
      registerLegacyRemeSearchAlias(ctx, { client, getConfig, defineTool });
    if (typeof ctx.effect === 'function') {
      ctx.effect(registerAlias, 'stenoMemory.legacyAlias()');
    } else {
      registerAlias();
    }
  }
}

export const Config = stenoPlugin.Config;
export const schema = stenoPlugin.schema;
export const CONFIG_JSON_SCHEMA = stenoPlugin.CONFIG_JSON_SCHEMA;

export {
  stenoPlugin,
  memoryPanel,
};

export * from './plugins/dsh-steno-plugin/package/index.mjs';
