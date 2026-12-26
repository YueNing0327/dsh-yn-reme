/**
 * Host-side entry for @local/dsh-memory-panel 0.3.2 (merged).
 *
 * The unified package reads the live SpaceRegistry on every RPC.
 * Standalone installations can still use a legacy router.
 *
 * Three-tier configuration resolution (zero hardcoded machine-local paths):
 *   1. Explicit plugin config (`config.routerFile` / `config.hotDir` via DSH Settings UI)
 *   2. Environment variables (`STENO_ROUTER_FILE` / `STENO_HOT_DIR`)
 *   3. Convention directory auto-discovery (read-only probe under `ctx.baseDir`
 *      and `os.homedir()`, e.g. `<profile>/steno/router.cjs` and `<profile>/steno/hot`)
 *   When none are found, returns a clear read-only 503 missing-configuration error
 *   without crashing, guessing arbitrary paths, or writing to disk.
 *
 * Strict read-only boundary:
 *   - Requires explicit user space selection on every space-scoped call.
 *   - Only calls the selected loopback service, with its own credentials.
 *   - Only forwards read jobs: list / load / search / health_check / status.
 *   - Reads published hot-layer JSON pools from disk (read-only).
 *   - NEVER writes sessions/notes, NEVER runs auto_memory or auto_dream,
 *     and NEVER registers agent tools.
 */
import { existsSync, lstatSync, readFileSync, realpathSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir as osHomedir } from 'node:os'
import { join, relative } from 'node:path'
import { pathToFileURL } from 'node:url'

export const name = 'dsh-memory-panel'
export const inject = []
export const version = '0.3.2'

const allowedJobs = Object.freeze(['list', 'load', 'search', 'health_check', 'status'])
// A frozen Set is still mutable. Never let external references change the gate.
export const READ_JOBS = new Set(allowedJobs)
export const REMOTE_METHODS = Object.freeze(['spaces', 'list', 'load', 'search', 'diagnostics', 'hot'])

const TEXT_FILE_PATTERN = /\.(md|markdown|txt|ya?ml)$/i
const REQUEST_TIMEOUT_MS = 30000

function isLoopbackEndpoint(endpoint) {
  const port = typeof endpoint === 'string' && /^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})$/.exec(endpoint)?.[1]
  return Boolean(port) && Number(port) <= 65535
}

const MISSING_ROUTER_MSG =
  '未配置分区路由文件（请在 DSH 插件设置中填写 routerFile、设置环境变量 STENO_ROUTER_FILE，或放置于约定目录 <profile>/steno/router.cjs）'
const MISSING_HOT_DIR_MSG =
  '未配置热层目录（请在 DSH 插件设置中填写 hotDir、设置环境变量 STENO_HOT_DIR，或放置于约定目录 <profile>/steno/hot）'

function failure(error, status = 0) {
  return { ok: false, status, answer: '', metadata: {}, error: String(error) }
}

function isExistingFile(filePath) {
  try {
    return existsSync(filePath) && statSync(filePath).isFile()
  } catch {
    return false
  }
}

function isHotLayerDir(dirPath) {
  try {
    if (!existsSync(dirPath) || !statSync(dirPath).isDirectory()) return false
    return isExistingFile(join(dirPath, 'public.json')) || isExistingFile(join(dirPath, 'pools', 'persona.json'))
  } catch {
    return false
  }
}

async function hostModule(packageName) {
  try {
    return await import('@deepseek-ai/' + packageName)
  } catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND' || !process.resourcesPath) throw error
    return import(
      pathToFileURL(join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai', packageName, 'lib/index.js'))
        .href
    )
  }
}

let Schemastery = null
try {
  const mod = await hostModule('schemastery')
  Schemastery = mod?.default || mod
} catch {
  Schemastery = null
}

function buildConfigSchema() {
  const pluginDesc = 'DSH 记忆侧栏只读网关配置（严格只读，不触发会话写入、自动记忆或梦境任务）'
  const routerDesc =
    '分区路由脚本路径（router.cjs）；留空时依次尝试环境变量 STENO_ROUTER_FILE 与约定目录（<profile>/steno/router.cjs）自动发现'
  const hotDesc =
    '热层只读目录（含 public.json 与 pools/）；留空时依次尝试环境变量 STENO_HOT_DIR 与约定目录（<profile>/steno/hot）自动发现'

  if (Schemastery && typeof Schemastery.object === 'function') {
    const strField = (desc) => {
      const field = Schemastery.string().default('').description(desc)
      return typeof field.volatile === 'function' ? field.volatile() : field
    }
    return Schemastery.object({
      routerFile: strField(routerDesc),
      hotDir: strField(hotDesc),
    }).description(pluginDesc)
  }

  // Standalone Cordis/Schemastery-compatible fallback when @deepseek-ai/schemastery is absent.
  const jsonSchema = {
    type: 'object',
    meta: { description: pluginDesc },
    dict: {
      routerFile: { type: 'string', meta: { default: '', description: routerDesc } },
      hotDir: { type: 'string', meta: { default: '', description: hotDesc } },
    },
  }
  const fallback = (input = {}) => ({
    routerFile: typeof input?.routerFile === 'string' ? input.routerFile : '',
    hotDir: typeof input?.hotDir === 'string' ? input.hotDir : '',
  })
  fallback.type = 'object'
  fallback.dict = jsonSchema.dict
  fallback.meta = jsonSchema.meta
  fallback.toJSON = () => jsonSchema
  return fallback
}

export const Config = buildConfigSchema()
export const schema = Config

function readCtxBaseDir(ctx) {
  try {
    if (typeof ctx?.get === 'function') {
      const fromGet = ctx.get('baseDir')
      if (typeof fromGet === 'string' && fromGet.trim()) return fromGet.trim()
    }
    if (typeof ctx?.baseDir === 'string' && ctx.baseDir.trim()) return ctx.baseDir.trim()
  } catch {
    // Cordis 4.x strict proxy throws on uninjected property access
  }
  return ''
}

export function conventionBaseDirs(ctx, options = {}) {
  const dirs = []
  const pushUnique = (dir) => {
    if (typeof dir === 'string' && dir.trim() && !dirs.includes(dir)) dirs.push(dir)
  }
  const baseDir = readCtxBaseDir(ctx)
  if (baseDir) {
    pushUnique(join(baseDir, 'steno'))
    pushUnique(join(baseDir, '.steno'))
  }
  let home = ''
  if (typeof options.homedir === 'string') {
    home = options.homedir.trim()
  } else {
    try {
      home = osHomedir()
    } catch {
      home = ''
    }
  }
  if (home) {
    pushUnique(join(home, '.dsh', 'profiles', 'desktop', 'steno'))
    pushUnique(join(home, '.dsh', 'steno'))
    pushUnique(join(home, '.steno'))
  }
  return dirs
}

function discoverConventionRouter(baseDirs) {
  for (const base of baseDirs) {
    for (const candidate of [join(base, 'router.cjs'), join(base, 'reme-spaces', 'router.cjs')]) {
      if (isExistingFile(candidate)) return candidate
    }
  }
  return ''
}

function discoverConventionHotDir(baseDirs) {
  for (const base of baseDirs) {
    for (const candidate of [join(base, 'hot'), join(base, 'hot', 'content'), join(base, 'content')]) {
      if (isHotLayerDir(candidate)) return candidate
    }
  }
  return ''
}

export function resolvePluginConfig(config = {}, env = process.env, ctx = undefined, options = {}) {
  const read = (value) => {
    const raw = typeof value?.get === 'function' ? value.get() : value
    return typeof raw === 'string' ? raw.trim() : ''
  }
  const cfgRouter = read(config?.routerFile)
  const cfgHot = read(config?.hotDir)
  const envRouter = typeof env?.STENO_ROUTER_FILE === 'string' ? env.STENO_ROUTER_FILE.trim() : ''
  const envHot = typeof env?.STENO_HOT_DIR === 'string' ? env.STENO_HOT_DIR.trim() : ''

  let routerFile = ''
  let routerSource = 'none'
  let hotDir = ''
  let hotSource = 'none'

  if (cfgRouter) {
    routerFile = cfgRouter
    routerSource = 'config'
  } else if (envRouter) {
    routerFile = envRouter
    routerSource = 'env'
  }

  if (cfgHot) {
    hotDir = cfgHot
    hotSource = 'config'
  } else if (envHot) {
    hotDir = envHot
    hotSource = 'env'
  }

  if (!routerFile || !hotDir) {
    const baseDirs = conventionBaseDirs(ctx, options)
    if (!routerFile) {
      const autoRouter = discoverConventionRouter(baseDirs)
      if (autoRouter) {
        routerFile = autoRouter
        routerSource = 'auto'
      }
    }
    if (!hotDir) {
      const autoHot = discoverConventionHotDir(baseDirs)
      if (autoHot) {
        hotDir = autoHot
        hotSource = 'auto'
      }
    }
  }

  return {
    routerFile,
    hotDir,
    sources: { routerFile: routerSource, hotDir: hotSource },
  }
}

export function isRelativeTextPath(path) {
  return (
    typeof path === 'string' &&
    TEXT_FILE_PATTERN.test(path) &&
    !/[:\\\p{Cc}]/u.test(path) &&
    path.split('/').every((part) => part && part !== '.' && part !== '..')
  )
}

function readHotLayer(directory) {
  if (!directory) return failure(MISSING_HOT_DIR_MSG, 503)
  const root = realpathSync.native(directory)
  if (lstatSync(directory).isSymbolicLink()) throw new Error('热层目录已重定向')
  const files = {}
  const modified = {}
  function read(key, optional = false) {
    const filename = key + '.json'
    const pool = key === 'rules' || key === 'persona'
    const direct = join(root, filename)
    const file = pool && !existsSync(direct) ? join(root, 'pools', filename) : direct
    if (optional && !existsSync(file)) return null
    const stat = lstatSync(file)
    if (relative(file, realpathSync.native(file)) || !stat.isFile() || stat.nlink > 1) {
      throw new Error('热层文件已重定向：' + filename)
    }
    files[key] = file
    modified[key] = stat.mtime.toISOString()
    try {
      return JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''))
    } catch {
      throw new Error('无法读取热层 JSON：' + filename)
    }
  }
  const persona = read('persona')
  const rules = read('rules')
  const catalog = read('public', true)
  const facts = Array.isArray(catalog) ? catalog : catalog?.public ?? []
  for (const rows of [persona, rules, facts]) {
    if (!Array.isArray(rows) || rows.some((row) => !row || typeof row !== 'object')) {
      throw new Error('热层数据必须是对象数组')
    }
  }
  return { ok: true, persona, rules, public: facts, release: read('release', true), files, modified }
}

export function createGatewayLogic(source, request = fetch, options = {}) {
  const registry = typeof source?.list === 'function' && typeof source?.get === 'function' ? source : null
  const router = registry ? null : source
  const routerError =
    typeof options.routerError === 'string' && options.routerError.trim()
      ? options.routerError.trim()
      : MISSING_ROUTER_MSG
  const timeoutMs =
    Number.isFinite(options.timeoutMs) && options.timeoutMs > 0 ? options.timeoutMs : REQUEST_TIMEOUT_MS

  function resolveSpace(spaceId) {
    if (!registry && !Array.isArray(router?.spaces)) throw Object.assign(new Error(routerError), { status: 503 })
    if (typeof spaceId !== 'string' || !spaceId) throw new Error('请先在面板里选择一个记忆空间')
    if (!registry && !router.enabled()) throw new Error('分区记忆（reme-spaces）当前未启用')
    const space = registry ? registry.get(spaceId) : router.spaces.find((candidate) => candidate.id === spaceId)
    if (!space || space.id !== spaceId) throw new Error('未知的记忆空间：' + spaceId)
    if (!registry && router.resolveSpace(space.root) !== space) throw new Error('记忆空间目录被重定向，拒绝读取：' + spaceId)
    if (!isLoopbackEndpoint(space.endpoint)) throw new Error('记忆空间端点不在本机白名单内：' + spaceId)
    return space
  }

  async function call(spaceId, job, payload) {
    if (!allowedJobs.includes(job)) return failure('面板只允许只读操作', 403)
    let space
    try {
      space = resolveSpace(spaceId)
      if (registry) {
        const result = await space.client.request(job, payload, space, space.requestTimeoutMs || timeoutMs)
        if (registry.get(spaceId) !== space) return failure(spaceId + ' 配置已更新，请重新读取', 409)
        if (!result.ok) return failure(spaceId + '：' + result.error, result.status)
        return result
      }
    } catch (error) {
      return failure((typeof spaceId === 'string' ? spaceId + '：' : '') + error.message, error?.status || 403)
    }
    let token = ''
    try {
      token = readFileSync(space.tokenFile, 'utf8').trim()
    } catch {
      return failure(spaceId + '：读不到该空间的服务凭据', 403)
    }
    if (!token) return failure(spaceId + '：该空间的服务凭据为空', 403)
    try {
      const response = await request(space.endpoint + '/' + job, {
        method: 'POST',
        redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-ReMe-API-Token': token },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(timeoutMs),
      })
      const body = await response.json().catch(() => ({}))
      const ok = response.ok && body.success !== false
      return {
        ok,
        status: response.status,
        answer: body.answer ?? '',
        metadata: body.metadata ?? {},
        error: ok ? '' : spaceId + '：' + String(body.answer || body.detail || 'HTTP ' + response.status).slice(0, 300),
      }
    } catch (error) {
      return failure(space.id + ' 服务无响应（' + space.endpoint + '）：' + (error?.message || error))
    }
  }

  return {
    spaces() {
      try {
        if (!registry && !Array.isArray(router?.spaces)) throw new Error(routerError)
        const spaces = registry ? (registry.panelSpaces?.() ?? registry.list()) : router.spaces
        return {
          ok: true,
          enabled: Boolean(registry || router.enabled()),
          spaces: spaces.map((space) => ({
            id: space.id,
            label: space.name || space.label || space.id,
            root: space.workspaceDirs?.join(' · ') || space.root || '',
            endpoint: !registry && isLoopbackEndpoint(space.endpoint) ? space.endpoint : '',
          })),
        }
      } catch (error) {
        return { ok: false, enabled: false, spaces: [], error: error.message }
      }
    },
    async list(input) {
      const result = await call(input?.space, 'list', {
        path: '',
        recursive: true,
        sort_by: 'mtime',
        extensions: ['md', 'markdown', 'txt', 'yaml', 'yml'],
        limit: 5000,
      })
      const items = Array.isArray(result.metadata?.items)
        ? result.metadata.items.filter((item) => typeof item === 'string')
        : []
      return { ...result, metadata: {}, files: items, limited: items.length >= 5000 }
    },
    async load(input) {
      if (!isRelativeTextPath(input?.path)) return failure('需要工作区内的相对文本路径', 400)
      const result = await call(input?.space, 'load', { path: input.path })
      return {
        ...result,
        content: result.ok ? String(result.answer ?? '') : undefined,
        path: typeof result.metadata?.path === 'string' ? result.metadata.path : input.path,
        mtime: typeof result.metadata?.mtime === 'string' ? result.metadata.mtime : undefined,
      }
    },
    async search(input) {
      const query = typeof input?.query === 'string' ? input.query.trim().slice(0, 1000) : ''
      if (!query) return failure('检索词为空', 400)
      const limit = Number.isFinite(input?.limit) ? Math.max(1, Math.min(50, Math.floor(input.limit))) : 30
      const minScore = Number.isFinite(input?.minScore) ? Math.max(0, input.minScore) : undefined
      return call(input?.space, 'search', { query, limit, min_score: minScore })
    },
    async diagnostics(input) {
      const [health, status] = await Promise.all([
        call(input?.space, 'health_check', {}),
        call(input?.space, 'status', {}),
      ])
      return { ok: health.ok && status.ok, health, status, error: health.error || status.error || '' }
    },
    async hot(input) {
      const id = input?.space
      try {
        const space = resolveSpace(id)
        if (space.hotEnabled === false) return failure(id + '：热层未启用', 403)
        if (registry) {
          await space.check()
          space.checkHot?.()
          if (registry.get(id) !== space) return failure(id + ' 配置已更新，请重新读取', 409)
        } else {
          const health = await call(id, 'health_check', {})
          if (!health.ok) return health
        }
        return readHotLayer(registry ? space.hotDir : space.hotDir || options.hotDir)
      } catch (error) {
        return failure((typeof id === 'string' ? id + '：' : '') + '读取热层失败：' + error.message, error.status || 503)
      }
    },
    // Exposed strictly for test verification of the read-only gate; NOT registered as an RPC method.
    _call: call,
  }
}

function buildRuntimeLogic(config, ctx, deps) {
  const resolved = resolvePluginConfig(config, deps.env ?? process.env, ctx, { homedir: deps.homeDir })
  let router = null
  let routerError = MISSING_ROUTER_MSG

  if (resolved.routerFile) {
    try {
      router = createRequire(import.meta.url)(resolved.routerFile)
      routerError = ''
    } catch (error) {
      router = null
      routerError = '无法加载分区路由文件（' + resolved.routerFile + '）：' + (error?.message || error)
    }
  }

  return {
    resolved,
    router,
    routerError,
    logic: createGatewayLogic(router, fetch, { hotDir: resolved.hotDir, routerError }),
  }
}

export async function apply(ctx, config = {}, deps = {}) {
  // Never discover or evaluate an unrelated legacy router in unified mode.
  let state = deps.registry ? { logic: createGatewayLogic(deps.registry) } : buildRuntimeLogic(config, ctx, deps)
  const { TypertRemoteService, Remote } = await hostModule('dsh-typert-protocol')
  const initializers = []

  class RemePanelGateway extends TypertRemoteService {
    constructor(context) {
      super(context, 'remePanel')
      for (const initialize of initializers) initialize.call(this)
    }
    spaces() {
      return state.logic.spaces()
    }
    list(input) {
      return state.logic.list(input)
    }
    load(input) {
      return state.logic.load(input)
    }
    search(input) {
      return state.logic.search(input)
    }
    diagnostics(input) {
      return state.logic.diagnostics(input)
    }
    hot(input) {
      return state.logic.hot(input)
    }
  }

  // Equivalent of decorating each method with @Remote("<name>").
  for (const method of REMOTE_METHODS) {
    Remote(method)(RemePanelGateway.prototype[method], {
      kind: 'method',
      name: method,
      static: false,
      private: false,
      addInitializer: (initialize) => initializers.push(initialize),
    })
  }

  await ctx.plugin(RemePanelGateway)
  if (deps.registry) return
  ctx.on?.('loader/volatile-update', () => {
    state = buildRuntimeLogic(config, ctx, deps)
    ctx.logger?.info?.(
      'dsh-memory-panel ' +
        version +
        ' reconfigured (router=' +
        state.resolved.sources.routerFile +
        ', hot=' +
        state.resolved.sources.hotDir +
        ')'
    )
  })

  if (state.router && Array.isArray(state.router.spaces)) {
    ctx.logger?.info?.(
      'dsh-memory-panel ' +
        version +
        ' active (merged read-only remePanel gateway; router=' +
        state.resolved.sources.routerFile +
        ', hot=' +
        state.resolved.sources.hotDir +
        '): ' +
        state.router.spaces.map((space) => space.id).join(',')
    )
  } else {
    ctx.logger?.warn?.('dsh-memory-panel ' + version + ' active (unconfigured/read-only): ' + state.routerError)
  }
}
