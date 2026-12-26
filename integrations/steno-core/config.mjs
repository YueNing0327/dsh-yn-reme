import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';

// No implicit listener. Managed endpoints are allocated by planSpaces only.
export const DEFAULT_HOT_ORDER = 10300;
export const DEFAULT_QUERY_GUIDE_ORDER = 10250;
export const DEFAULT_HOT_MAX_TOKENS = 4096;
export const DEFAULT_MAX_QUERIES = 3;
export const DEFAULT_MAX_QUERY_LENGTH = 4096;
export const DEFAULT_SEARCH_LIMIT = 18;
export const DEFAULT_LIST_LIMIT = 100;
export const DEFAULT_LOAD_MAX_CHARS = 65536;
export const DEFAULT_FIND_MAX_FILES = 50;
export const DEFAULT_FIND_MAX_MATCHES = 20;
export const DEFAULT_FIND_MAX_MATCHES_PER_FILE = 5;
export const DEFAULT_REQUEST_TIMEOUT_MS = 90000;

export function validEndpoint(endpoint) {
  if (typeof endpoint !== 'string' || !endpoint.trim()) return false;
  try {
    const parsed = new URL(endpoint);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    if (parsed.username || parsed.password || parsed.search || parsed.hash) return false;
    return true;
  } catch {
    return false;
  }
}

export function normalizeEndpoint(endpoint) {
  return String(endpoint || '').trim().replace(/\/+$/, '');
}

export function unwrapVolatile(options = {}) {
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

function readStringOption(optionsValue, envValue, fallback = '') {
  if (typeof optionsValue === 'string' && optionsValue.trim()) return optionsValue.trim();
  if (typeof envValue === 'string' && envValue.trim()) return envValue.trim();
  return fallback;
}

function readIntOption(value, min, max, fallback) {
  if (value === undefined || value === null || value === '') return fallback;
  const num = Math.round(Number(value));
  if (!Number.isFinite(num)) return fallback;
  return Math.max(min, Math.min(max, num));
}

function readBoolOption(optionsValue, envValue, fallback) {
  if (typeof optionsValue === 'boolean') return optionsValue;
  if (typeof envValue === 'string') {
    const lower = envValue.trim().toLowerCase();
    if (lower === '1' || lower === 'true' || lower === 'yes') return true;
    if (lower === '0' || lower === 'false' || lower === 'no') return false;
  }
  return fallback;
}

function expandHome(rawPath, homeDir) {
  if (!rawPath) return '';
  if (rawPath === '~') return homeDir;
  if (rawPath.startsWith('~/') || rawPath.startsWith('~\\')) {
    return join(homeDir, rawPath.slice(2));
  }
  return rawPath;
}

/**
 * Resolve the base directory for out-of-the-box convention discovery:
 * ctx.baseDir > options.baseDir > env.DSH_PROFILE_DIR > <DSH_HOME|~/.dsh>/profiles/desktop
 */
export function discoverBaseDir({ baseDir, env = process.env, homeDir = homedir() } = {}) {
  if (typeof baseDir === 'string' && baseDir.trim()) {
    return resolve(expandHome(baseDir.trim(), homeDir));
  }
  if (typeof env.DSH_PROFILE_DIR === 'string' && env.DSH_PROFILE_DIR.trim()) {
    return resolve(expandHome(env.DSH_PROFILE_DIR.trim(), homeDir));
  }
  const dshHome =
    typeof env.DSH_HOME === 'string' && env.DSH_HOME.trim()
      ? expandHome(env.DSH_HOME.trim(), homeDir)
      : join(homeDir, '.dsh');
  return resolve(join(dshHome, 'profiles', 'desktop'));
}

/**
 * Three-tier configuration resolution:
 * 1. Explicit plugin config (`options`)
 * 2. Environment variables (`STENO_*`)
 * 3. Out-of-the-box convention defaults (`<baseDir>/steno/hot`, etc.)
 */
export function resolveConfig(rawOptions = {}, env = process.env, runtime = {}) {
  const options = unwrapVolatile(rawOptions);
  const homeDir = runtime.homeDir || homedir();
  const baseDir = discoverBaseDir({
    baseDir: runtime.baseDir || options.baseDir,
    env,
    homeDir,
  });

  const endpoint = normalizeEndpoint(
    readStringOption(options.endpoint, env.STENO_ENDPOINT),
  );
  if (endpoint && !validEndpoint(endpoint)) {
    throw new Error('steno-memory invalid endpoint: must be http(s) URL without credentials, query, or fragment');
  }

  const hotEnabled = readBoolOption(options.hotEnabled, env.STENO_HOT_ENABLED, true);
  const autoDiscoverPaths = readBoolOption(options.autoDiscoverPaths, env.STENO_AUTO_DISCOVER, true);
  const initDefaultDirs = readBoolOption(options.initDefaultDirs, env.STENO_INIT_DEFAULT_DIRS, true);

  const explicitHotDir = expandHome(readStringOption(options.hotDir, env.STENO_HOT_DIR, ''), homeDir);
  let hotDir = explicitHotDir;
  let hotDirAutoDiscovered = false;

  if (!hotEnabled) {
    hotDir = '';
  } else if (!hotDir && autoDiscoverPaths) {
    hotDir = join(baseDir, 'steno', 'hot');
    hotDirAutoDiscovered = true;
  }

  if (hotDir && !isAbsolute(hotDir)) {
    throw new Error('steno-memory invalid hotDir: must be an absolute path when specified');
  }

  const explicitEvidenceDir = expandHome(
    readStringOption(options.evidenceDir, env.STENO_EVIDENCE_DIR, ''),
    homeDir,
  );
  const evidenceEnabled = readBoolOption(options.evidenceEnabled, env.STENO_EVIDENCE_ENABLED, false);
  const evidenceDir =
    explicitEvidenceDir || (evidenceEnabled && autoDiscoverPaths ? join(baseDir, 'steno', 'evidence') : '');

  if (evidenceDir && !isAbsolute(evidenceDir)) {
    throw new Error('steno-memory invalid evidenceDir: must be an absolute path when specified');
  }

  const tokenFile = expandHome(readStringOption(options.tokenFile, env.STENO_TOKEN_FILE, ''), homeDir);
  if (tokenFile && !isAbsolute(tokenFile)) {
    throw new Error('steno-memory invalid tokenFile: must be an absolute path when specified');
  }

  const authToken = readStringOption(options.authToken, env.STENO_API_TOKEN, '');
  const tokenHeader = readStringOption(options.tokenHeader, env.STENO_TOKEN_HEADER, 'X-ReMe-API-Token');
  const languageRaw = readStringOption(options.language, env.STENO_LANGUAGE, 'zh').toLowerCase();
  const language = languageRaw === 'en' ? 'en' : 'zh';

  return {
    baseDir,
    endpoint,
    authToken,
    tokenFile,
    tokenHeader,
    language,
    searchLimit: readIntOption(options.searchLimit ?? env.STENO_SEARCH_LIMIT, 1, 50, DEFAULT_SEARCH_LIMIT),
    listLimit: readIntOption(options.listLimit ?? env.STENO_LIST_LIMIT, 1, 500, DEFAULT_LIST_LIMIT),
    loadMaxChars: readIntOption(options.loadMaxChars ?? env.STENO_LOAD_MAX_CHARS, 1024, 524288, DEFAULT_LOAD_MAX_CHARS),
    findMaxFiles: readIntOption(options.findMaxFiles ?? env.STENO_FIND_MAX_FILES, 1, 200, DEFAULT_FIND_MAX_FILES),
    findMaxMatches: readIntOption(options.findMaxMatches ?? env.STENO_FIND_MAX_MATCHES, 1, 100, DEFAULT_FIND_MAX_MATCHES),
    findMaxMatchesPerFile: readIntOption(
      options.findMaxMatchesPerFile ?? env.STENO_FIND_MAX_MATCHES_PER_FILE,
      1,
      20,
      DEFAULT_FIND_MAX_MATCHES_PER_FILE,
    ),
    maxQueries: readIntOption(options.maxQueries ?? env.STENO_MAX_QUERIES, 1, 3, DEFAULT_MAX_QUERIES),
    maxQueryLength: readIntOption(options.maxQueryLength ?? env.STENO_MAX_QUERY_LENGTH, 32, 4096, DEFAULT_MAX_QUERY_LENGTH),
    requestTimeoutMs: readIntOption(options.requestTimeoutMs ?? env.STENO_TIMEOUT_MS, 500, 120000, DEFAULT_REQUEST_TIMEOUT_MS),
    hotEnabled,
    autoDiscoverPaths,
    initDefaultDirs,
    hotDir,
    hotDirAutoDiscovered,
    evidenceDir,
    hotOrder: readIntOption(options.hotOrder, 0, 100000, DEFAULT_HOT_ORDER),
    hotMaxTokens: readIntOption(options.hotMaxTokens ?? env.STENO_HOT_MAX_TOKENS, 256, 32768, DEFAULT_HOT_MAX_TOKENS),
    hotDryRun: readBoolOption(options.hotDryRun, env.STENO_HOT_DRY_RUN, false),
    skipChatPreset: readBoolOption(options.skipChatPreset, env.STENO_SKIP_CHAT_PRESET, true),
    enableHotTool: readBoolOption(options.enableHotTool, env.STENO_ENABLE_HOT_TOOL, true),
    enableWriteTools: readBoolOption(options.enableWriteTools, env.STENO_ENABLE_WRITE_TOOLS, true),
    enableQueryGuide: readBoolOption(options.enableQueryGuide, env.STENO_ENABLE_QUERY_GUIDE, false),
    queryGuideOrder: readIntOption(options.queryGuideOrder, 0, 100000, DEFAULT_QUERY_GUIDE_ORDER),
    customQueryGuide: readStringOption(options.customQueryGuide, env.STENO_CUSTOM_QUERY_GUIDE, ''),
    rootAgentsOnly: readBoolOption(options.rootAgentsOnly, env.STENO_ROOT_AGENTS_ONLY, true),
  };
}

/**
 * Initialize default template files for first-run out-of-the-box experience (UTF-8, zero BOM).
 */
export function ensureDefaultDirs(config, logger = console) {
  if (!config.initDefaultDirs || !config.hotDir) {
    return { initialized: false, createdFiles: [] };
  }
  const createdFiles = [];
  try {
    mkdirSync(config.hotDir, { recursive: true });
    for (const filename of ['rules.json', 'persona.json']) {
      const target = join(config.hotDir, filename);
      if (!existsSync(target)) {
        writeFileSync(target, '[]\n', 'utf8');
        createdFiles.push(target);
      }
    }
    if (config.evidenceDir) {
      mkdirSync(config.evidenceDir, { recursive: true });
    }
    return { initialized: true, createdFiles };
  } catch (error) {
    logger?.warn?.(`steno-memory: failed to initialize default dirs: ${error.message}`);
    return { initialized: false, createdFiles, error: error.message };
  }
}
