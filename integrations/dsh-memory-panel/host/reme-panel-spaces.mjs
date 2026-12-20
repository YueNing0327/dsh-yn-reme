// reme-panel-spaces 0.2.0
// Read-only RPC gateway for the sidebar memory panel (@local/dsh-memory-panel).
//
// Why it exists: reme-spaces 1.0.0 replaced the shared ReMe panel client with a
// stub that refuses every call, because the sidebar has no session/workspace
// identity. This gateway lets the *user* pick a workspace space explicitly in
// the panel. It only forwards read jobs (list / load / search / health_check /
// status) to that space's own local service with that space's own token, and
// reads the published hot-layer pools from disk. It never writes, never runs
// auto_memory / auto_dream, and is not registered as an agent tool.
import {readFileSync, statSync} from 'node:fs'
import {createRequire} from 'node:module'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'

export const name = 'reme-panel-spaces'
export const inject = []
export const version = '0.2.0'

const ROUTER_FILE = 'F:/肥龙专用/work/reme-spaces/router.cjs'
const HOT_DIR = 'F:/肥龙专用/work/pools-generic-20261211/content'
const SPACE_LABELS = {dragon: '肥龙专区', fish: '肥鱼专区', claude: '克劳德专区', gemini: '哈吉米专区', interlink: '互联专区'}
const READ_JOBS = new Set(['list', 'load', 'search', 'health_check', 'status'])
const ENDPOINT_PATTERN = /^http:\/\/127\.0\.0\.1:346[1-5]$/
const TEXT_FILE_PATTERN = /\.(md|markdown|txt|ya?ml)$/i
const REQUEST_TIMEOUT_MS = 10000

function failure(error, status = 0) {
  return {ok: false, status, answer: '', metadata: {}, error: String(error)}
}

function isRelativeTextPath(path) {
  return typeof path === 'string' && TEXT_FILE_PATTERN.test(path) && !/[:\\\x00-\x1f]/.test(path) &&
    path.split('/').every(part => part && part !== '.' && part !== '..')
}

function readJson(file) {
  return JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''))
}

function modifiedAt(file) {
  try { return statSync(file).mtime.toISOString() } catch { return '' }
}

async function hostModule(packageName) {
  try { return await import('@deepseek-ai/' + packageName) }
  catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND' || !process.resourcesPath) throw error
    return import(pathToFileURL(join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai', packageName, 'lib/index.js')).href)
  }
}

export function createGatewayLogic(router, request = fetch) {
  function resolveSpace(spaceId) {
    if (typeof spaceId !== 'string' || !spaceId) throw new Error('请先在面板里选择一个记忆专区')
    if (!router.enabled()) throw new Error('分区记忆（reme-spaces）当前未启用')
    const space = router.spaces.find(candidate => candidate.id === spaceId)
    if (!space) throw new Error('未知的记忆专区：' + spaceId)
    if (router.resolveSpace(space.root) !== space) throw new Error('记忆专区目录被重定向，拒绝读取：' + spaceId)
    if (!ENDPOINT_PATTERN.test(space.endpoint)) throw new Error('记忆专区端点不在本机白名单内：' + spaceId)
    return space
  }

  async function call(spaceId, job, payload) {
    if (!READ_JOBS.has(job)) return failure('面板只允许只读操作')
    let space
    try { space = resolveSpace(spaceId) } catch (error) { return failure(error.message, 403) }
    let token = ''
    try { token = readFileSync(space.tokenFile, 'utf8').trim() } catch { return failure('读不到该专区的服务凭据', 403) }
    if (!token) return failure('该专区的服务凭据为空', 403)
    try {
      const response = await request(space.endpoint + '/' + job, {
        method: 'POST',
        redirect: 'error',
        headers: {'Content-Type': 'application/json', 'X-ReMe-API-Token': token},
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      })
      const body = await response.json().catch(() => ({}))
      const ok = response.ok && body.success !== false
      return {
        ok,
        status: response.status,
        answer: body.answer ?? '',
        metadata: body.metadata ?? {},
        error: ok ? '' : String(body.answer || body.detail || ('HTTP ' + response.status)).slice(0, 300),
      }
    } catch (error) {
      return failure(space.id + ' 服务无响应（' + space.endpoint + '）：' + (error?.message || error))
    }
  }

  return {
    spaces() {
      let enabled = false
      try { enabled = router.enabled() } catch {}
      return {
        ok: true,
        enabled,
        spaces: router.spaces.map(space => ({id: space.id, label: SPACE_LABELS[space.id] || space.id, root: space.root, endpoint: space.endpoint})),
      }
    },
    async list(input) {
      const result = await call(input?.space, 'list', {
        path: '', recursive: true, sort_by: 'mtime', extensions: ['md', 'markdown', 'txt', 'yaml', 'yml'], limit: 5000,
      })
      const items = Array.isArray(result.metadata?.items) ? result.metadata.items.filter(item => typeof item === 'string') : []
      return {...result, metadata: {}, files: items, limited: items.length >= 5000}
    },
    async load(input) {
      if (!isRelativeTextPath(input?.path)) return failure('需要工作区内的相对文本路径')
      const result = await call(input?.space, 'load', {path: input.path})
      return {
        ...result,
        content: result.ok ? String(result.answer ?? '') : undefined,
        path: typeof result.metadata?.path === 'string' ? result.metadata.path : input.path,
        mtime: typeof result.metadata?.mtime === 'string' ? result.metadata.mtime : undefined,
      }
    },
    async search(input) {
      const query = typeof input?.query === 'string' ? input.query.trim().slice(0, 1000) : ''
      if (!query) return failure('检索词为空')
      const limit = Number.isFinite(input?.limit) ? Math.max(1, Math.min(50, Math.floor(input.limit))) : 30
      const minScore = Number.isFinite(input?.minScore) ? Math.max(0, input.minScore) : undefined
      return call(input?.space, 'search', {query, limit, min_score: minScore})
    },
    async diagnostics(input) {
      const [health, status] = await Promise.all([call(input?.space, 'health_check', {}), call(input?.space, 'status', {})])
      return {ok: health.ok || status.ok, health, status, error: health.ok ? '' : health.error}
    },
    hot() {
      try {
        const files = {
          persona: join(HOT_DIR, 'pools/persona.json'),
          rules: join(HOT_DIR, 'pools/rules.json'),
          public: join(HOT_DIR, 'public.json'),
          release: join(HOT_DIR, 'release.json'),
        }
        const catalog = readJson(files.public)
        let release = null
        try { release = readJson(files.release) } catch {}
        return {
          ok: true,
          persona: readJson(files.persona),
          rules: readJson(files.rules),
          public: Array.isArray(catalog.public) ? catalog.public : [],
          release,
          files,
          modified: {persona: modifiedAt(files.persona), rules: modifiedAt(files.rules), public: modifiedAt(files.public)},
        }
      } catch (error) {
        return failure('读取热层失败：' + (error?.message || error))
      }
    },
  }
}

const REMOTE_METHODS = ['spaces', 'list', 'load', 'search', 'diagnostics', 'hot']

export async function apply(ctx) {
  const router = createRequire(import.meta.url)(ROUTER_FILE)
  const {TypertRemoteService, Remote} = await hostModule('dsh-typert-protocol')
  const logic = createGatewayLogic(router)
  const initializers = []

  class RemePanelGateway extends TypertRemoteService {
    constructor(context) {
      super(context, 'remePanel')
      for (const initialize of initializers) initialize.call(this)
    }
    spaces() { return logic.spaces() }
    list(input) { return logic.list(input) }
    load(input) { return logic.load(input) }
    search(input) { return logic.search(input) }
    diagnostics(input) { return logic.diagnostics(input) }
    // No parameter: the gateway matches RPC args to parameter names, so the client calls it with {}.
    hot() { return logic.hot() }
  }

  // Equivalent of decorating each method with @Remote("<name>").
  for (const method of REMOTE_METHODS) {
    Remote(method)(RemePanelGateway.prototype[method], {
      kind: 'method', name: method, static: false, private: false,
      addInitializer: initialize => initializers.push(initialize),
    })
  }

  ctx.plugin(RemePanelGateway)
  ctx.logger.info('reme-panel-spaces ' + version + ' active: ' + router.spaces.map(space => space.id).join(','))
}
