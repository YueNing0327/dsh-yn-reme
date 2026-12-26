import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import {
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

const spaceFields = {
  id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$', description: '稳定 ID；改名只需修改显示名' },
  name: { type: 'string', description: '显示名（默认取 ID）' },
  workspaceDirs: { type: 'array', items: { type: 'string' }, default: [], description: '绑定的工作目录（绝对路径，含子目录）' },
  autoMemoryEnabled: { type: 'boolean', default: true, description: '自动记忆' },
  autoMemoryInterval: { type: 'integer', minimum: 1, maximum: 1000, default: 5, description: '每几轮投递自动记忆' },
  autoMemoryRetryMs: { type: 'integer', minimum: 1000, maximum: 60000, default: 1000, description: '投递重试间隔（毫秒）' },
  autoDreamEnabled: { type: 'boolean', default: false, description: '启用本空间后台整理（仅托管）' },
  dreamCron: { type: 'string', default: '0 23 * * *', description: '后台整理计划（五段 cron）' },
  sharedReadSpaces: { type: 'array', items: { type: 'string' }, default: [], description: '允许显式只读查询的其他空间 ID（默认无）' },
  sharedHotDir: { type: 'boolean', default: false, description: '允许多个空间显式指定同一外部热层目录' },
  dataDir: { type: 'string', description: '高级：独立数据目录，留空自动创建' },
  endpoint: { type: 'string', description: '高级：本机回环 HTTP 地址，托管时留空自动分配' },
  tokenFile: { type: 'string', description: '高级：独立 API Token 文件路径（非令牌值）' },
  hotDir: { type: 'string', description: '高级：本空间热层目录' },
  managed: { type: 'boolean', default: true, description: '由插件托管服务；接入已有服务请关闭并填写地址和 Token 文件' },
};

export const CONFIG_JSON_SCHEMA = Object.freeze({
  type: 'object',
  description: 'Steno Memory Plugin v3.1 configuration',
  properties: {
    spaces: {
      type: 'array', default: [], description: '独立记忆空间；留空自动创建 default',
      items: { type: 'object', required: ['id'], properties: spaceFields },
    },
    workspaceDir: { type: 'string', description: 'Steno 运行目录（含共享 Python 环境与空间状态）' },
    autoStartBackend: { type: 'boolean', description: '旧单空间：是否托管后端' },
    enableMemoryPanel: { type: 'boolean', description: '显示只读侧栏' },
    enableLegacyRemeAlias: { type: 'boolean', description: '兼容旧搜索工具（默认关闭）' },
    autoMemoryEnabled: spaceFields.autoMemoryEnabled,
    autoMemoryInterval: spaceFields.autoMemoryInterval,
    autoMemoryRetryMs: spaceFields.autoMemoryRetryMs,
    autoDreamEnabled: spaceFields.autoDreamEnabled,
    dreamCron: spaceFields.dreamCron,
    endpoint: {
      type: 'string',
      default: '',
      description: '旧单空间地址；留空由插件分配本机端口',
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
      default: true,
      description: '默认仅允许主会话；关闭后子代理仍须通过所属空间校验',
    },
  },
});

function buildSchemasteryConfig(z) {
  // No nested volatile refs. Cordis commits the entire validated array as one value.
  function field(spec) {
    const item = spec.type === 'array' ? z.array(z.string())
      : spec.type === 'boolean' ? z.boolean()
      : spec.type === 'integer' ? z.natural().min(spec.minimum).max(spec.maximum)
      : z.string();
    return item.description(spec.description);
  }
  const row = z.object(Object.fromEntries(Object.entries(spaceFields).map(([key, spec]) => [
    key, key === 'id' ? field(spec).required() : field(spec),
  ])));
  // The browser receives the typed form schema. A damaged row already on
  // disk must nevertheless reach the planner; throwing from Cordis schema
  // validation here would prevent every unrelated library from mounting.
  const formSpaces = z.array(row).default([]).description(CONFIG_JSON_SCHEMA.properties.spaces.description).volatile();
  const spaces = z.array(z.any()).default([]).description(CONFIG_JSON_SCHEMA.properties.spaces.description).volatile();
  spaces.toJSON = () => formSpaces.toJSON();
  const checkedEndpoint = (() => {
    const form = z
      .string()
      .description(CONFIG_JSON_SCHEMA.properties.endpoint.description)
      .default('')
      .volatile();
    const host = z
      .transform(z.string(), value => {
        if (value && !validEndpoint(value)) {
          throw new TypeError('Invalid Steno endpoint: must be http(s) URL without credentials, query, or fragment');
        }
        return value;
      })
      .description(CONFIG_JSON_SCHEMA.properties.endpoint.description)
      .default('')
      .volatile();
    host.toJSON = () => form.toJSON();
    return host;
  })();

  return z.object({
    spaces,
    workspaceDir: field(CONFIG_JSON_SCHEMA.properties.workspaceDir),
    autoStartBackend: field(CONFIG_JSON_SCHEMA.properties.autoStartBackend).volatile(),
    enableMemoryPanel: field(CONFIG_JSON_SCHEMA.properties.enableMemoryPanel),
    enableLegacyRemeAlias: field(CONFIG_JSON_SCHEMA.properties.enableLegacyRemeAlias),
    autoMemoryEnabled: field(spaceFields.autoMemoryEnabled).volatile(),
    autoMemoryInterval: field(spaceFields.autoMemoryInterval).volatile(),
    autoMemoryRetryMs: field(spaceFields.autoMemoryRetryMs).volatile(),
    autoDreamEnabled: field(spaceFields.autoDreamEnabled).volatile(),
    dreamCron: field(spaceFields.dreamCron).volatile(),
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
    rootAgentsOnly: z.boolean().default(true).description(CONFIG_JSON_SCHEMA.properties.rootAgentsOnly.description).volatile(),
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
  const mod = await import('@deepseek-ai/schemastery').catch(error => {
    if (!process.resourcesPath || error.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    return import(pathToFileURL(join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai/schemastery/lib/index.js')).href);
  });
  const z = mod.default ?? mod;
  resolvedSchema = buildSchemasteryConfig(z);
} catch {
  resolvedSchema = buildFallbackSchema();
}

export const Config = resolvedSchema;
export const schema = resolvedSchema;
