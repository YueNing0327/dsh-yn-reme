import {
  DEFAULT_ENDPOINT,
  DEFAULT_FIND_MAX_FILES,
  DEFAULT_FIND_MAX_MATCHES,
  DEFAULT_FIND_MAX_MATCHES_PER_FILE,
  DEFAULT_HOT_MAX_TOKENS,
  DEFAULT_HOT_ORDER,
  DEFAULT_LIST_LIMIT,
  DEFAULT_LOAD_MAX_CHARS,
  DEFAULT_MAX_QUERIES,
  DEFAULT_MAX_QUERY_LENGTH,
  DEFAULT_QUERY_GUIDE_ORDER,
  DEFAULT_REQUEST_TIMEOUT_MS,
  DEFAULT_SEARCH_LIMIT,
  validEndpoint,
} from './config.mjs';

export const CONFIG_JSON_SCHEMA = Object.freeze({
  type: 'object',
  description: 'Steno Memory Plugin v3.1 configuration',
  properties: {
    endpoint: {
      type: 'string',
      default: DEFAULT_ENDPOINT,
      description: 'Steno / ReMe HTTP service URL (e.g. http://127.0.0.1:3457)',
    },
    authToken: {
      type: 'string',
      default: '',
      description: 'Optional bearer token for authenticated gateways',
    },
    tokenFile: {
      type: 'string',
      default: '',
      description: 'Optional absolute path to a local API token file',
    },
    language: {
      type: 'string',
      enum: ['zh', 'en'],
      default: 'zh',
      description: 'Language for built-in query guidance prompt',
    },
    searchLimit: {
      type: 'integer',
      minimum: 1,
      maximum: 50,
      default: DEFAULT_SEARCH_LIMIT,
      description: 'Default maximum results returned by steno_search',
    },
    maxQueries: {
      type: 'integer',
      minimum: 1,
      maximum: 16,
      default: DEFAULT_MAX_QUERIES,
      description: 'Maximum total queries (primary + supplementary) per steno_search call',
    },
    maxQueryLength: {
      type: 'integer',
      minimum: 32,
      maximum: 4000,
      default: DEFAULT_MAX_QUERY_LENGTH,
      description: 'Maximum character length per query string',
    },
    listLimit: {
      type: 'integer',
      minimum: 1,
      maximum: 500,
      default: DEFAULT_LIST_LIMIT,
      description: 'Default maximum entries returned by steno_list',
    },
    loadMaxChars: {
      type: 'integer',
      minimum: 1024,
      maximum: 524288,
      default: DEFAULT_LOAD_MAX_CHARS,
      description: 'Maximum characters returned by steno_load before truncation',
    },
    findMaxFiles: {
      type: 'integer',
      minimum: 1,
      maximum: 200,
      default: DEFAULT_FIND_MAX_FILES,
      description: 'Maximum files scanned per steno_find literal keyword search',
    },
    findMaxMatches: {
      type: 'integer',
      minimum: 1,
      maximum: 100,
      default: DEFAULT_FIND_MAX_MATCHES,
      description: 'Default maximum total matching snippets returned by steno_find',
    },
    findMaxMatchesPerFile: {
      type: 'integer',
      minimum: 1,
      maximum: 20,
      default: DEFAULT_FIND_MAX_MATCHES_PER_FILE,
      description: 'Maximum matching snippets returned per file in steno_find',
    },
    requestTimeoutMs: {
      type: 'integer',
      minimum: 500,
      maximum: 120000,
      default: DEFAULT_REQUEST_TIMEOUT_MS,
      description: 'HTTP request timeout in milliseconds',
    },
    hotEnabled: {
      type: 'boolean',
      default: true,
      description: 'Enable hot-layer system prompt attachment (order 10300)',
    },
    autoDiscoverPaths: {
      type: 'boolean',
      default: true,
      description: 'Automatically discover <profile>/steno/hot when hotDir is empty',
    },
    initDefaultDirs: {
      type: 'boolean',
      default: true,
      description: 'Automatically create empty rules.json and persona.json templates on first run',
    },
    hotDir: {
      type: 'string',
      default: '',
      description: 'Optional custom absolute directory containing rules.json and persona.json (empty = auto-discover)',
    },
    evidenceDir: {
      type: 'string',
      default: '',
      description: 'Optional absolute directory for hot-layer audit traces',
    },
    hotOrder: {
      type: 'integer',
      minimum: 0,
      maximum: 100000,
      default: DEFAULT_HOT_ORDER,
      description: 'System prompt section order for hot-layer attachment',
    },
    hotMaxTokens: {
      type: 'integer',
      minimum: 256,
      maximum: 32768,
      default: DEFAULT_HOT_MAX_TOKENS,
      description: 'Token budget for hot-layer packing',
    },
    hotDryRun: {
      type: 'boolean',
      default: false,
      description: 'When true, skip injecting hot-layer text into system prompts',
    },
    skipChatPreset: {
      type: 'boolean',
      default: true,
      description: 'Skip hot-layer and query-guide injection in the lightweight chat preset',
    },
    enableHotTool: {
      type: 'boolean',
      default: true,
      description: 'Expose the read-only steno_hot tool',
    },
    enableWriteTools: {
      type: 'boolean',
      default: true,
      description: 'Expose steno_write for creating or updating memory notes and summaries',
    },
    enableQueryGuide: {
      type: 'boolean',
      default: false,
      description: 'Optionally also attach the memory query guidance section to the system prompt (default false; guidance is already in steno_search tool description)',
    },
    queryGuideOrder: {
      type: 'integer',
      minimum: 0,
      maximum: 100000,
      default: DEFAULT_QUERY_GUIDE_ORDER,
      description: 'System prompt section order for optional query guidance',
    },
    customQueryGuide: {
      type: 'string',
      default: '',
      description: 'Optional custom query guidance text replacing the built-in guidance in steno_search (and steno-query-guide when enabled)',
    },
    rootAgentsOnly: {
      type: 'boolean',
      default: false,
      description: 'Restrict Steno tools to root sessions (skip subagents)',
    },
  },
});

function buildSchemasteryConfig(z) {
  const checkedEndpoint = (() => {
    const form = z
      .string()
      .description(CONFIG_JSON_SCHEMA.properties.endpoint.description)
      .default(DEFAULT_ENDPOINT)
      .volatile();
    const host = z
      .transform(z.string(), value => {
        if (!validEndpoint(value)) {
          throw new TypeError('Invalid Steno endpoint: must be http(s) URL without credentials, query, or fragment');
        }
        return value;
      })
      .description(CONFIG_JSON_SCHEMA.properties.endpoint.description)
      .default(DEFAULT_ENDPOINT)
      .volatile();
    host.toJSON = () => form.toJSON();
    return host;
  })();

  return z.object({
    endpoint: checkedEndpoint,
    authToken: z.string().default('').description(CONFIG_JSON_SCHEMA.properties.authToken.description).volatile(),
    tokenFile: z.string().default('').description(CONFIG_JSON_SCHEMA.properties.tokenFile.description).volatile(),
    language: z.union(['zh', 'en']).default('zh').description(CONFIG_JSON_SCHEMA.properties.language.description).volatile(),
    searchLimit: z.natural().min(1).max(50).default(DEFAULT_SEARCH_LIMIT).description(CONFIG_JSON_SCHEMA.properties.searchLimit.description).volatile(),
    maxQueries: z.natural().min(1).max(16).default(DEFAULT_MAX_QUERIES).description(CONFIG_JSON_SCHEMA.properties.maxQueries.description).volatile(),
    maxQueryLength: z.natural().min(32).max(4000).default(DEFAULT_MAX_QUERY_LENGTH).description(CONFIG_JSON_SCHEMA.properties.maxQueryLength.description).volatile(),
    listLimit: z.natural().min(1).max(500).default(DEFAULT_LIST_LIMIT).description(CONFIG_JSON_SCHEMA.properties.listLimit.description).volatile(),
    loadMaxChars: z.natural().min(1024).max(524288).default(DEFAULT_LOAD_MAX_CHARS).description(CONFIG_JSON_SCHEMA.properties.loadMaxChars.description).volatile(),
    findMaxFiles: z.natural().min(1).max(200).default(DEFAULT_FIND_MAX_FILES).description(CONFIG_JSON_SCHEMA.properties.findMaxFiles.description).volatile(),
    findMaxMatches: z.natural().min(1).max(100).default(DEFAULT_FIND_MAX_MATCHES).description(CONFIG_JSON_SCHEMA.properties.findMaxMatches.description).volatile(),
    findMaxMatchesPerFile: z.natural().min(1).max(20).default(DEFAULT_FIND_MAX_MATCHES_PER_FILE).description(CONFIG_JSON_SCHEMA.properties.findMaxMatchesPerFile.description).volatile(),
    requestTimeoutMs: z.natural().min(500).max(120000).default(DEFAULT_REQUEST_TIMEOUT_MS).description(CONFIG_JSON_SCHEMA.properties.requestTimeoutMs.description).volatile(),
    hotEnabled: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.hotEnabled.description).volatile(),
    autoDiscoverPaths: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.autoDiscoverPaths.description).volatile(),
    initDefaultDirs: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.initDefaultDirs.description).volatile(),
    hotDir: z.string().default('').description(CONFIG_JSON_SCHEMA.properties.hotDir.description).volatile(),
    evidenceDir: z.string().default('').description(CONFIG_JSON_SCHEMA.properties.evidenceDir.description).volatile(),
    hotOrder: z.natural().min(0).max(100000).default(DEFAULT_HOT_ORDER).description(CONFIG_JSON_SCHEMA.properties.hotOrder.description).volatile(),
    hotMaxTokens: z.natural().min(256).max(32768).default(DEFAULT_HOT_MAX_TOKENS).description(CONFIG_JSON_SCHEMA.properties.hotMaxTokens.description).volatile(),
    hotDryRun: z.boolean().default(false).description(CONFIG_JSON_SCHEMA.properties.hotDryRun.description).volatile(),
    skipChatPreset: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.skipChatPreset.description).volatile(),
    enableHotTool: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.enableHotTool.description).volatile(),
    enableWriteTools: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.enableWriteTools.description).volatile(),
    enableQueryGuide: z.boolean().default(false).description(CONFIG_JSON_SCHEMA.properties.enableQueryGuide.description).volatile(),
    queryGuideOrder: z.natural().min(0).max(100000).default(DEFAULT_QUERY_GUIDE_ORDER).description(CONFIG_JSON_SCHEMA.properties.queryGuideOrder.description).volatile(),
    customQueryGuide: z.string().default('').description(CONFIG_JSON_SCHEMA.properties.customQueryGuide.description).volatile(),
    rootAgentsOnly: z.boolean().default(false).description(CONFIG_JSON_SCHEMA.properties.rootAgentsOnly.description).volatile(),
  });
}

function buildFallbackSchema() {
  const schemaObj = {
    ...CONFIG_JSON_SCHEMA,
    toJSON() {
      return CONFIG_JSON_SCHEMA;
    },
    parse(input = {}) {
      return { ...input };
    },
  };
  return schemaObj;
}

let resolvedSchema;
try {
  const mod = await import('@deepseek-ai/schemastery');
  const z = mod.default ?? mod;
  resolvedSchema = buildSchemasteryConfig(z);
} catch {
  resolvedSchema = buildFallbackSchema();
}

export const Config = resolvedSchema;
export const schema = resolvedSchema;
