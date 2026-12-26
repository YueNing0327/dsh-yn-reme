// Run with node test/acceptance.mjs; --live requires an explicit standalone test router.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import {
  Config,
  READ_JOBS,
  REMOTE_METHODS,
  createGatewayLogic,
  isRelativeTextPath,
  name as pluginName,
  resolvePluginConfig,
  schema,
  version as pluginVersion,
} from '../package/lib/index.js'
import { verifyRegistryPanel } from './registry.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(__dirname, '..')
const PKG = join(ROOT, 'package')
const testRoot = process.env.STENO_PANEL_TEST_TMPDIR || tmpdir()
const LIVE = process.argv.includes('--live')

async function detectRealSchemastery() {
  try {
    const mod = await import('@deepseek-ai/schemastery')
    return typeof (mod?.default || mod)?.object === 'function'
  } catch (error) {
    if (error?.code !== 'ERR_MODULE_NOT_FOUND' || !process.resourcesPath) return false
    try {
      const mod = await import(
        pathToFileURL(
          join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai/schemastery/lib/index.js')
        ).href
      )
      return typeof (mod?.default || mod)?.object === 'function'
    } catch {
      return false
    }
  }
}

const HAS_REAL_SCHEMASTERY = await detectRealSchemastery()

const results = []
function pass(label, detail = '') {
  results.push({ label, detail })
  console.log(`[PASS] ${label}${detail ? ' — ' + detail : ''}`)
}

// ============================================================================
// 1. Syntax check (node --check) & UTF-8 No-BOM verification
// ============================================================================
{
  const jsFiles = [
    join(PKG, 'lib/index.js'),
    join(PKG, 'lib/client.js'),
    join(ROOT, 'test/acceptance.mjs'),
  ]
  for (const file of jsFiles) {
    execFileSync(process.execPath, ['--check', file], { stdio: 'pipe' })
  }
  pass('node --check syntax verification', `${jsFiles.length} JS/MJS files valid`)

  const noBomFiles = [
    join(PKG, 'package.json'),
    join(PKG, 'cordis.patch.yml'),
    join(PKG, 'README.md'),
    join(PKG, 'lib/index.js'),
    join(PKG, 'lib/client.js'),
    join(ROOT, 'test/acceptance.mjs'),
  ]
  for (const file of noBomFiles) {
    const buf = readFileSync(file)
    const hasBom = buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf
    assert.equal(hasBom, false, `UTF-8 BOM found in ${file}`)
  }
  pass('UTF-8 No-BOM verification', `${noBomFiles.length} files verified BOM-free`)
}

// ============================================================================
// 2. Package metadata & static read-only boundary audit
// ============================================================================
{
  const pkgJson = JSON.parse(readFileSync(join(PKG, 'package.json'), 'utf8'))
  assert.equal(pkgJson.name, '@local/dsh-memory-panel')
  assert.equal(pkgJson.version, '0.3.2')
  assert.equal(pkgJson.main, './lib/index.js')
  assert.equal(pkgJson.exports['.'], './lib/index.js')
  assert.equal(pkgJson.exports['./client'], './lib/client.js')
  assert.ok(Object.values(pkgJson.peerDependencies).every((version) => version === '*'))
  assert.equal(pluginName, 'dsh-memory-panel')
  assert.equal(pluginVersion, '0.3.2')

  // Cordis Config / schema export verification
  assert.equal(Config, schema, 'Config and schema exports must match')
  assert.equal(typeof Config, 'function', 'Config must be callable')
  assert.equal(typeof Config.toJSON, 'function', 'Config.toJSON must be available for DSH settings UI')
  const schemaJson = Config.toJSON()
  assert.equal(Config.type, 'object')
  assert.equal(Config.dict?.routerFile?.type, 'string')
  assert.equal(Config.dict?.hotDir?.type, 'string')
  if (HAS_REAL_SCHEMASTERY) {
    const root = schemaJson.refs?.[schemaJson.uid]
    const routerNode = schemaJson.refs?.[root?.dict?.routerFile]
    const hotNode = schemaJson.refs?.[root?.dict?.hotDir]
    assert.equal(root?.type, 'object')
    assert.equal(routerNode?.type, 'string')
    assert.equal(routerNode?.meta?.default, '')
    assert.equal(routerNode?.meta?.volatile, true)
    assert.equal(hotNode?.type, 'string')
    assert.equal(hotNode?.meta?.default, '')
    assert.equal(hotNode?.meta?.volatile, true)

    const emptyCfg = Config({})
    assert.deepEqual(Object.keys(emptyCfg).sort(), ['hotDir', 'routerFile'])
    assert.equal(typeof emptyCfg.routerFile?.get, 'function')
    assert.equal(typeof emptyCfg.hotDir?.get, 'function')
    assert.equal(emptyCfg.routerFile.get(), '')
    assert.equal(emptyCfg.hotDir.get(), '')

    const fullCfg = Config({ routerFile: '/a/router.cjs', hotDir: '/a/hot' })
    assert.deepEqual(Object.keys(fullCfg).sort(), ['hotDir', 'routerFile'])
    assert.equal(fullCfg.routerFile.get(), '/a/router.cjs')
    assert.equal(fullCfg.hotDir.get(), '/a/hot')
  } else {
    assert.equal(schemaJson.type, 'object')
    assert.equal(schemaJson.dict?.routerFile?.type, 'string')
    assert.equal(schemaJson.dict?.routerFile?.meta?.default, '')
    assert.equal(schemaJson.dict?.hotDir?.type, 'string')
    assert.equal(schemaJson.dict?.hotDir?.meta?.default, '')
    assert.deepEqual(Config({}), { routerFile: '', hotDir: '' })
    assert.deepEqual(Config({ routerFile: '/a/router.cjs', hotDir: '/a/hot' }), {
      routerFile: '/a/router.cjs',
      hotDir: '/a/hot',
    })
  }

  assert.deepEqual([...READ_JOBS].sort(), ['health_check', 'list', 'load', 'search', 'status'])
  assert.deepEqual([...REMOTE_METHODS], ['spaces', 'list', 'load', 'search', 'diagnostics', 'hot'])

  const hostSrc = readFileSync(join(PKG, 'lib/index.js'), 'utf8')
  for (const forbidden of ['writeFileSync', 'writeFile(', 'appendFile', 'unlinkSync', 'rmSync', 'ctx.tools', 'auto_memory', 'auto_dream']) {
    // Allow comments mentioning auto_memory/auto_dream; strip comments before checking code
    const codeOnly = hostSrc.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
    assert.equal(codeOnly.includes(forbidden), false, `Forbidden token in host code: ${forbidden}`)
  }

  const clientSrc = readFileSync(join(PKG, 'lib/client.js'), 'utf8')
  const clientCodeOnly = clientSrc.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
  for (const forbidden of ['settings/update', 'settings/describe', 'remeStatus/', 'auto_memory', 'auto_dream']) {
    assert.equal(clientCodeOnly.includes(forbidden), false, `Forbidden token in client code: ${forbidden}`)
  }
  assert.equal(clientCodeOnly.includes('const GATEWAY = "remePanel/"'), true)

  pass('Static read-only & metadata audit', '0 write/dream/auto_memory/agent-tool hooks in host or client')
}

// ============================================================================
// 2b. Static scan: ZERO hardcoded machine-local absolute paths in package/
// ============================================================================
{
  const hardcodedHits = []
  const absPathPatterns = [
    /\bF:[\\/]/gi,
    /\bC:[\\/]Users[\\/]/gi,
    /[A-Za-z]:[\\/](?:肥龙|肥鱼|克劳德|哈吉米|互联)/g,
  ]
  function walkPkg(dir) {
    let count = 0
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        count += walkPkg(full)
      } else {
        count += 1
        const text = readFileSync(full, 'utf8')
        const lines = text.split(/\r?\n/)
        lines.forEach((line, idx) => {
          for (const re of absPathPatterns) {
            re.lastIndex = 0
            if (re.test(line)) {
              hardcodedHits.push(`${full}:${idx + 1}: ${line.trim().slice(0, 120)}`)
            }
          }
        })
      }
    }
    return count
  }
  const scanned = walkPkg(PKG)
  assert.deepEqual(hardcodedHits, [], `Hardcoded local paths found in package/:\n${hardcodedHits.join('\n')}`)
  pass('Zero hardcoded absolute paths in package/', `${scanned} files scanned, 0 hits`)
}

// ============================================================================
// 2c. Three-tier Config / Env / Auto-discovery & unconfigured graceful degradation
// ============================================================================
{
  const autoTmp = mkdtempSync(join(testRoot, 'panel-discovery-'))
  const emptyBase = join(autoTmp, 'empty-profile')
  const emptyHome = join(autoTmp, 'empty-home')
  const profileBase = join(autoTmp, 'profile-with-steno')
  const homeBase = join(autoTmp, 'home-with-steno')
  mkdirSync(emptyBase, { recursive: true })
  mkdirSync(emptyHome, { recursive: true })
  mkdirSync(join(profileBase, 'steno', 'hot'), { recursive: true })
  mkdirSync(join(homeBase, '.dsh', 'profiles', 'desktop', 'steno'), { recursive: true })
  mkdirSync(join(homeBase, '.dsh', 'steno', 'hot'), { recursive: true })

  try {
    // 1. Nothing configured & no convention files -> clean empty + 503 degradation
    const noneRes = resolvePluginConfig({}, {}, { baseDir: emptyBase }, { homedir: emptyHome })
    assert.deepEqual(noneRes, {
      routerFile: '',
      hotDir: '',
      sources: { routerFile: 'none', hotDir: 'none' },
    })

    // 2. Zero-env convention auto-discovery via ctx.baseDir (<profile>/steno/router.cjs & <profile>/steno/hot)
    const profileRouter = join(profileBase, 'steno', 'router.cjs')
    const profileHot = join(profileBase, 'steno', 'hot')
    writeFileSync(profileRouter, 'module.exports = { spaces: [], enabled: () => false, resolveSpace: () => null }\n', 'utf8')
    writeFileSync(join(profileHot, 'public.json'), '{"public":[]}\n', 'utf8')

    const autoProfile = resolvePluginConfig({}, {}, { baseDir: profileBase }, { homedir: emptyHome })
    assert.equal(autoProfile.routerFile, profileRouter)
    assert.equal(autoProfile.hotDir, profileHot)
    assert.deepEqual(autoProfile.sources, { routerFile: 'auto', hotDir: 'auto' })

    // 3. Zero-env convention auto-discovery via os.homedir() (~/.dsh/profiles/desktop/steno & ~/.dsh/steno/hot)
    const homeRouter = join(homeBase, '.dsh', 'profiles', 'desktop', 'steno', 'router.cjs')
    const homeHot = join(homeBase, '.dsh', 'steno', 'hot')
    writeFileSync(homeRouter, 'module.exports = { spaces: [], enabled: () => false, resolveSpace: () => null }\n', 'utf8')
    writeFileSync(join(homeHot, 'public.json'), '{"public":[]}\n', 'utf8')

    const autoHome = resolvePluginConfig({}, {}, { baseDir: emptyBase }, { homedir: homeBase })
    assert.equal(autoHome.routerFile, homeRouter)
    assert.equal(autoHome.hotDir, homeHot)
    assert.deepEqual(autoHome.sources, { routerFile: 'auto', hotDir: 'auto' })

    // 4. Priority: env overrides auto-discovery; explicit config overrides env
    const envRes = resolvePluginConfig(
      {},
      { STENO_ROUTER_FILE: ' /env/router.cjs ', STENO_HOT_DIR: ' /env/hot ' },
      { baseDir: profileBase },
      { homedir: homeBase }
    )
    assert.deepEqual(envRes, {
      routerFile: '/env/router.cjs',
      hotDir: '/env/hot',
      sources: { routerFile: 'env', hotDir: 'env' },
    })

    const cfgRes = resolvePluginConfig(
      { routerFile: ' /cfg/router.cjs ', hotDir: ' /cfg/hot ' },
      { STENO_ROUTER_FILE: '/env/router.cjs', STENO_HOT_DIR: '/env/hot' },
      { baseDir: profileBase },
      { homedir: homeBase }
    )
    assert.deepEqual(cfgRes, {
      routerFile: '/cfg/router.cjs',
      hotDir: '/cfg/hot',
      sources: { routerFile: 'config', hotDir: 'config' },
    })

    // 5. Unconfigured graceful 503 degradation (0 crashes, 0 HTTP calls)
    let leakedFetch = 0
    const unconfigured = createGatewayLogic(null, async () => {
      leakedFetch += 1
      throw new Error('must not call fetch when unconfigured')
    })
    const sp = unconfigured.spaces()
    assert.equal(sp.ok, false)
    assert.equal(sp.enabled, false)
    assert.deepEqual(sp.spaces, [])
    assert.match(sp.error, /routerFile|STENO_ROUTER_FILE|<profile>\/steno\/router\.cjs/)

    const lst = await unconfigured.list({ space: 'delta' })
    assert.equal(lst.ok, false)
    assert.equal(lst.status, 503)
    assert.match(lst.error, /routerFile|STENO_ROUTER_FILE/)

    const hot = await unconfigured.hot({ space: 'missing' })
    assert.equal(hot.ok, false)
    assert.equal(hot.status, 503)
    assert.match(hot.error, /routerFile|STENO_ROUTER_FILE/)

    assert.equal(leakedFetch, 0)
    pass(
      'Cordis Config schema, 3-tier resolution & zero-env auto-discovery',
      'config > env > convention auto (ctx.baseDir & homedir); 503 read-only fallback with 0 crashes'
    )
  } finally {
    rmSync(autoTmp, { recursive: true, force: true })
  }
}

// ============================================================================
// 3. Legacy router: mock multi-space isolation, list/search/detail/diagnostics, cross-zone rejection,
//    hot-layer read-only, and zero-write trigger verification
// ============================================================================
const tmpDir = mkdtempSync(join(testRoot, 'panel-acceptance-'))
mkdirSync(join(tmpDir, 'tokens'), { recursive: true })
mkdirSync(join(tmpDir, 'hot', 'pools'), { recursive: true })

try {
  const spaceDefs = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'project-2'].map((id, index) => {
    const s = { id, name: '工作区 ' + id, root: join(tmpDir, id), endpoint: 'http://127.0.0.1:' + (42070 + index) }
    const tokenFile = join(tmpDir, 'tokens', `${s.id}.token`)
    const token = `tok-${s.id}-secret-2026`
    writeFileSync(tokenFile, token + '\n', 'utf8')
    return Object.freeze({ ...s, tokenFile, token })
  })

  const hotFiles = {
    persona: join(tmpDir, 'hot', 'pools', 'persona.json'),
    rules: join(tmpDir, 'hot', 'pools', 'rules.json'),
    public: join(tmpDir, 'hot', 'public.json'),
    release: join(tmpDir, 'hot', 'release.json'),
  }
  writeFileSync(hotFiles.persona, JSON.stringify([{ id: 'P1', title: 'User', text: 'Direct & concise' }]), 'utf8')
  writeFileSync(hotFiles.rules, JSON.stringify([{ id: 'R1', title: 'No BOM', text: 'Never write UTF-8 BOM' }]), 'utf8')
  writeFileSync(
    hotFiles.public,
    JSON.stringify({ public: [{ id: 'PUB1', title: 'Multiple Spaces', text: 'Strict isolation', sources: ['daily/delta-note.md'] }] }),
    'utf8'
  )
  writeFileSync(hotFiles.release, JSON.stringify({ version: '2026-12-25', tokens: 420 }), 'utf8')

  const hotSnapshotBefore = Object.fromEntries(
    Object.entries(hotFiles).map(([k, p]) => [k, { content: readFileSync(p, 'utf8'), mtimeMs: statSync(p).mtimeMs }])
  )

  let routerEnabled = true
  let redirectedSpaceId = null
  const mockRouter = {
    spaces: spaceDefs,
    enabled: () => routerEnabled,
    resolveSpace: (root) => {
      const found = spaceDefs.find((s) => s.root === root)
      if (!found) throw new Error('Unknown workspace')
      if (redirectedSpaceId && found.id === redirectedSpaceId) return { ...found, redirected: true }
      return found
    },
  }

  const httpLog = []
  const mockRequest = async (url, init) => {
    const parsed = new URL(url)
    const job = parsed.pathname.replace(/^\//, '')
    const token = init?.headers?.['X-ReMe-API-Token']
    const body = JSON.parse(init?.body || '{}')
    httpLog.push({ url, endpoint: parsed.origin, job, token, body, method: init?.method, redirect: init?.redirect })

    const space = spaceDefs.find((s) => s.endpoint === parsed.origin)
    if (!space) return { ok: false, status: 404, json: async () => ({ success: false, detail: 'unknown endpoint' }) }
    if (token !== space.token) {
      return { ok: false, status: 401, json: async () => ({ success: false, detail: 'token mismatch' }) }
    }

    if (job === 'list') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          metadata: { items: [`daily/${space.id}-note.md`, `topics/${space.id}-ref.yaml`] },
        }),
      }
    }
    if (job === 'load') {
      if (!String(body.path).includes(space.id)) {
        return { ok: false, status: 404, json: async () => ({ success: false, detail: 'not found in this space' }) }
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          answer: `# ${space.name}\n\nOnly belongs to ${space.id}. See [[topics/${space.id}-ref.yaml]].`,
          metadata: { path: body.path, mtime: '2026-12-25T07:00:00Z' },
        }),
      }
    }
    if (job === 'search') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          answer: `hit:${space.id}:${body.query}`,
          metadata: {
            results: [{ path: `daily/${space.id}-note.md`, score: 0.95, snippet: `Match for ${body.query} in ${space.id}` }],
            counts: { total: 1 },
          },
        }),
      }
    }
    if (job === 'health_check') {
      return { ok: true, status: 200, json: async () => ({ success: true, answer: 'healthy', metadata: { space: space.id } }) }
    }
    if (job === 'status') {
      return { ok: true, status: 200, json: async () => ({ success: true, answer: 'running', metadata: { version: '1.0', space: space.id } }) }
    }
    throw new Error(`UNEXPECTED NON-READ JOB REACHED SERVER: ${job}`)
  }

  const logic = createGatewayLogic(mockRouter, mockRequest, { hotDir: join(tmpDir, 'hot') })

  // 3a. spaces()
  const sp = logic.spaces()
  assert.equal(sp.ok, true)
  assert.equal(sp.enabled, true)
  assert.deepEqual(sp.spaces.map((s) => s.id), spaceDefs.map((s) => s.id))
  assert.deepEqual(sp.spaces.map((s) => s.label), spaceDefs.map((s) => s.name))
  pass('Explicit multi-space discovery (mock)', sp.spaces.map((s) => `${s.id}=${s.label}`).join(', '))

  // 3b. Per-zone list / search / detail / diagnostics
  for (const s of spaceDefs) {
    const listRes = await logic.list({ space: s.id })
    assert.equal(listRes.ok, true, `${s.id} list failed`)
    assert.deepEqual(listRes.files, [`daily/${s.id}-note.md`, `topics/${s.id}-ref.yaml`])

    const loadRes = await logic.load({ space: s.id, path: `daily/${s.id}-note.md` })
    assert.equal(loadRes.ok, true, `${s.id} load failed`)
    assert.match(loadRes.content, new RegExp(`Only belongs to ${s.id}`))
    assert.equal(loadRes.mtime, '2026-12-25T07:00:00Z')

    const searchRes = await logic.search({ space: s.id, query: 'isolation', limit: 5 })
    assert.equal(searchRes.ok, true, `${s.id} search failed`)
    assert.equal(searchRes.answer, `hit:${s.id}:isolation`)
    assert.equal(searchRes.metadata.results[0].path, `daily/${s.id}-note.md`)

    const diagRes = await logic.diagnostics({ space: s.id })
    assert.equal(diagRes.ok, true, `${s.id} diagnostics failed`)
    assert.equal(diagRes.health.ok, true)
    assert.equal(diagRes.status.ok, true)

    // Cross-zone note lookup (asking space A for space B's file -> 404, never routed to space B)
    const other = spaceDefs.find((x) => x.id !== s.id)
    const crossNote = await logic.load({ space: s.id, path: `daily/${other.id}-note.md` })
    assert.equal(crossNote.ok, false)
    assert.equal(crossNote.status, 404)
  }
  pass('Per-zone list / search / detail / diagnostics (arbitrary IDs + ports)', 'strict per-space routing & token isolation verified')

  // 3c. Cross-zone & security rejections (must NOT trigger any HTTP call)
  const logCountBeforeRejects = httpLog.length

  assert.equal((await logic.list({})).ok, false)
  assert.equal((await logic.list({ space: '' })).ok, false)
  assert.equal((await logic.list({ space: 'nonexistent' })).ok, false)
  assert.equal((await logic.search({ space: 'delta', query: '   ' })).ok, false)

  // Path traversal & illegal paths
  for (const badPath of [
    '../bravo/note.md',
    'a/../../alpha/secret.md',
    'X:/test/a.md',
    'Y:\\directory\\a.md',
    '/etc/passwd.md',
    'a/b.jsonl',
    'a/b.js',
    'a/./b.md',
    'a//b.md',
    'bad\x00.md',
    '',
    null,
  ]) {
    assert.equal(isRelativeTextPath(badPath), false, `Expected invalid path: ${String(badPath)}`)
    const res = await logic.load({ space: 'delta', path: badPath })
    assert.equal(res.ok, false, `Expected load rejection for path: ${String(badPath)}`)
  }

  // Redirected space root rejection
  redirectedSpaceId = 'bravo'
  assert.equal((await logic.list({ space: 'bravo' })).ok, false)
  redirectedSpaceId = null

  // Disabled reme-spaces rejection
  routerEnabled = false
  assert.equal((await logic.list({ space: 'delta' })).ok, false)
  routerEnabled = true

  // Out-of-whitelist endpoint rejection
  const rogueRouter = {
    spaces: [Object.freeze({ id: 'rogue', root: join(tmpDir, 'rogue'), endpoint: 'http://192.0.2.1:42070', tokenFile: spaceDefs[0].tokenFile })],
    enabled: () => true,
    resolveSpace: (r) => rogueRouter.spaces.find((x) => x.root === r),
  }
  const rogueLogic = createGatewayLogic(rogueRouter, mockRequest, { hotDir: join(tmpDir, 'hot') })
  for (const endpoint of [
    'http://192.0.2.1:42070',
    'http://127.0.0.1:65536',
    'http://127.0.0.1:0',
    'http://127.0.0.1:50000/private',
    'http://127.0.0.1:50000@host',
    'http://127.0.0.1:50000#bad',
  ]) {
    rogueRouter.spaces[0] = { ...rogueRouter.spaces[0], endpoint }
    assert.equal((await rogueLogic.list({ space: 'rogue' })).ok, false)
  }
  assert.equal((await logic.hot({})).ok, false)
  assert.equal((await logic.hot({ space: 'unknown' })).ok, false)

  assert.equal(httpLog.length, logCountBeforeRejects, 'Rejected requests must NEVER emit HTTP traffic')
  pass('Cross-zone, traversal, redirect, disabled & endpoint rejections', '0 HTTP requests leaked')

  // 3d. Zero-write trigger verification across all forbidden jobs
  const forbiddenJobs = [
    'write',
    'write_create_only',
    'save',
    'delete',
    'remove',
    'update',
    'auto_memory',
    'auto_dream',
    'dream',
    'consolidate',
    'memorize',
    'compact',
    'ingest',
  ]
  for (const job of forbiddenJobs) {
    const res = await logic._call('delta', job, { content: 'must not write' })
    assert.equal(res.ok, false, `Forbidden job ${job} must fail`)
    assert.equal(res.status, 403)
  }
  assert.equal(httpLog.length, logCountBeforeRejects, 'Forbidden write/dream jobs must NEVER emit HTTP traffic')

  // Verify every HTTP call ever recorded used only READ_JOBS, redirect:'error', and exact matching space token
  for (const entry of httpLog) {
    assert.equal(READ_JOBS.has(entry.job), true, `Non-read job in HTTP log: ${entry.job}`)
    assert.equal(entry.redirect, 'error')
    const owner = spaceDefs.find((s) => s.endpoint === entry.endpoint)
    assert.ok(owner, `Unknown endpoint in HTTP log: ${entry.endpoint}`)
    assert.equal(entry.token, owner.token, `Cross-zone token leak on ${entry.endpoint}`)
  }
  pass('Zero-write & token-isolation audit', `${forbiddenJobs.length} forbidden jobs blocked; ${httpLog.length} HTTP calls 100% read-only & isolated`)

  // 3e. Hot-layer read-only viewing
  const hot = await logic.hot({ space: 'delta' })
  assert.equal(hot.ok, true, hot.error)
  assert.equal(hot.persona.length, 1)
  assert.equal(hot.rules.length, 1)
  assert.equal(hot.public.length, 1)
  assert.equal(hot.release.tokens, 420)
  for (const [k, p] of Object.entries(hotFiles)) {
    assert.equal(readFileSync(p, 'utf8'), hotSnapshotBefore[k].content, `Hot file ${k} content changed`)
    assert.equal(statSync(p).mtimeMs, hotSnapshotBefore[k].mtimeMs, `Hot file ${k} mtime changed`)
  }
  pass('Hot-layer read-only viewing (mock)', 'persona/rules/public/release loaded with 0 disk writes')

  // ============================================================================
  // 4. Client bundle <-> Merged host gateway E2E integration
  // ============================================================================
  const clientCode = readFileSync(join(PKG, 'lib/client.js'), 'utf8')
  let loadedModule = null
  const windowStub = { __ModuleLoader__: { load: (m) => { loadedModule = m } } }
  new Function('window', clientCode)(windowStub)
  assert.equal(loadedModule.id, '@local/dsh-memory-panel')

  const reactStub = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
    useEffect: () => {},
    useMemo: (fn) => fn(),
    useCallback: (fn) => fn,
    useRef: (v) => ({ current: v }),
  }
  const clientExports = loadedModule.factory((id) => {
    if (id === 'react') return reactStub
    throw new Error('Unexpected client require: ' + id)
  })
  assert.deepEqual(clientExports.inject, ['slots', 'connection'])

  const rpcLog = []
  const rpcStub = {
    async call(route, method, payload) {
      assert.equal(route, '/api')
      rpcLog.push({ method, payload })
      assert.ok(method.startsWith('remePanel/'), `Client called non-remePanel RPC: ${method}`)
      const fn = method.slice('remePanel/'.length)
      assert.ok(REMOTE_METHODS.includes(fn), `Client called unlisted RPC method: ${fn}`)
      const value = await logic[fn](payload?.args?.input)
      return { ok: true, value }
    },
  }
  const slotRegs = []
  const ctxStub = {
    slots: {
      inject: (_name, cb) => cb(),
      register: (opts, component) => {
        slotRegs.push({ opts, component })
        return () => {}
      },
    },
    get: (k) => (k === 'connection' ? { rpc: rpcStub } : undefined),
  }

  // Ensure client never touches global fetch
  const origFetch = globalThis.fetch
  globalThis.fetch = () => {
    throw new Error('Client bundle must NEVER call fetch directly')
  }
  try {
    clientExports.apply(ctxStub)
    assert.equal(slotRegs.length, 2)
    assert.equal(slotRegs[0].opts.name, 'sidebar.panellist')
    assert.equal(slotRegs[0].opts.id, 'memory')
    assert.equal(slotRegs[1].opts.name, 'main')
    assert.equal(slotRegs[1].opts.key, 'memory')

    const store = clientExports.__test.createStore()
    await store.loadSpaces()
    assert.equal(store.getSnapshot().spaces.list.length, spaceDefs.length)
    assert.equal(store.getSnapshot().space, '')
    await store.setSpace('delta')
    assert.deepEqual(store.getSnapshot().paths, ['daily/delta-note.md', 'topics/delta-ref.yaml'])
    await store.ensureNote('daily/delta-note.md')
    assert.match(store.peek('daily/delta-note.md').text, /Only belongs to delta/)
    await store.runSearch('isolation')
    assert.equal(store.getSnapshot().search.results.length, 1)
    await store.loadHot()
    assert.equal(store.getSnapshot().hot.data.public.length, 1)
    await store.loadDiagnostics()
    assert.equal(store.getSnapshot().diag.data.health.ok, true)
  } finally {
    globalThis.fetch = origFetch
  }
  pass('Client <-> Merged Gateway E2E integration', `${rpcLog.length} RPC calls strictly within remePanel/* read-only surface`)
  await verifyRegistryPanel({ tmpDir, clientCode, pass })
} finally {
  rmSync(tmpDir, { recursive: true, force: true })
}

// ============================================================================
// 5. Optional Live Read-Only Verification (--live)
// ============================================================================
if (LIVE) {
  const { STENO_ROUTER_FILE: routerFile, STENO_HOT_DIR: hotDir } = process.env
  assert.ok(routerFile, 'LIVE mode requires STENO_ROUTER_FILE env var')
  assert.ok(hotDir, 'LIVE mode requires STENO_HOT_DIR env var')
  const router = createRequire(import.meta.url)(routerFile)
  const liveLogic = createGatewayLogic(router, fetch, { hotDir })

  const sp = liveLogic.spaces()
  assert.equal(sp.ok, true)
  assert.ok(sp.spaces.length > 0)
  const selected = sp.spaces[0].id

  const summary = []
  for (const { id } of sp.spaces) {
    const list = await liveLogic.list({ space: id })
    assert.equal(list.ok, true, `live ${id} list: ${list.error}`)
    const first = list.files.find((f) => f.endsWith('.md')) || list.files[0]
    const load = first ? await liveLogic.load({ space: id, path: first }) : { ok: true, content: '' }
    assert.equal(load.ok, true, `live ${id} load: ${load.error}`)
    const search = await liveLogic.search({ space: id, query: 'DSH', limit: 3 })
    assert.equal(search.ok, true, `live ${id} search: ${search.error}`)
    const diag = await liveLogic.diagnostics({ space: id })
    assert.equal(diag.ok, true, `live ${id} diagnostics: ${diag.error}`)
    summary.push(`${id}(files=${list.files.length},firstBytes=${(load.content || '').length},hits=${(search.metadata?.results || []).length},health=${diag.health.ok})`)
  }
  pass('LIVE multi-space list/load/search/diagnostics (read-only)', summary.join('; '))

  assert.equal((await liveLogic.list({})).ok, false)
  assert.equal((await liveLogic.list({ space: 'nope' })).ok, false)
  assert.equal((await liveLogic.load({ space: selected, path: '../x.md' })).ok, false)
  assert.equal((await liveLogic.load({ space: selected, path: 'C:/x.md' })).ok, false)
  assert.equal((await liveLogic._call(selected, 'auto_dream', {})).ok, false)
  assert.equal((await liveLogic._call(selected, 'write', {})).ok, false)
  pass('LIVE cross-zone & write-trigger rejections', 'all rejected with ok=false')

  const hot = await liveLogic.hot({ space: selected })
  assert.equal(hot.ok, true, hot.error)
  pass('LIVE hot-layer read-only viewing', `persona=${hot.persona.length}, rules=${hot.rules.length}, public=${hot.public.length}, releaseTokens=${hot.release?.tokens}`)
}

console.log(`\nALL ACCEPTANCE CHECKS PASSED (${results.length} suites, mode=${LIVE ? 'mock+live' : 'mock'}).`)
