import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createServer } from 'node:http';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  apply,
  buildSearchPayload,
  Config,
  HOT_SECTION_NAME,
  normalizeQueries,
  PLUGIN_VERSION,
  QUERY_GUIDE_SECTION_NAME,
  resolveConfig,
  sanitizeRelativePath,
  schema,
  TOOL_STENO_FIND,
  TOOL_STENO_HOT,
  TOOL_STENO_LIST,
  TOOL_STENO_LOAD,
  TOOL_STENO_SEARCH,
  TOOL_STENO_WRITE,
} from '../package/index.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = resolve(HERE, '..');
const PACKAGE_DIR = join(PROJECT_ROOT, 'package');

function walkFiles(dir, result = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) {
      walkFiles(full, result);
    } else {
      result.push(full);
    }
  }
  return result;
}

function createMockCtx({ preset = 'ptc-lean', baseDir } = {}) {
  const registeredTools = new Map();
  const sections = [];
  const logs = { info: [], warn: [], error: [] };
  const provided = new Map();
  const events = new Map();

  const ctx = {
    baseDir,
    logger: {
      info: msg => logs.info.push(String(msg)),
      warn: msg => logs.warn.push(String(msg)),
      error: msg => logs.error.push(String(msg)),
    },
    tools: {
      register(tool) {
        registeredTools.set(tool.name, tool);
        return () => registeredTools.delete(tool.name);
      },
    },
    systemPrompt: {
      section(spec) {
        sections.push(spec);
      },
    },
    effect(fn) {
      return fn();
    },
    on(name, handler) {
      events.set(name, handler);
    },
    provide(key, value) {
      provided.set(key, value);
    },
    get(service) {
      if (service === 'agentPresets') {
        return { composedPreset: () => preset };
      }
      return undefined;
    },
  };

  return { ctx, registeredTools, sections, logs, provided, events };
}

function writeHotPools(dir, { rules, persona }) {
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'rules.json'), JSON.stringify(rules, null, 2) + '\n', 'utf8');
  writeFileSync(join(dir, 'persona.json'), JSON.stringify(persona, null, 2) + '\n', 'utf8');
}

const results = [];
async function runCase(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`[PASS] ${name}`);
  } catch (error) {
    results.push({ name, ok: false, error: error.stack || error.message });
    console.error(`[FAIL] ${name}: ${error.message}`);
  }
}

// 1. Syntax check via node --check
await runCase('syntax: node --check on all .mjs files', () => {
  const mjsFiles = walkFiles(PROJECT_ROOT).filter(f => f.endsWith('.mjs'));
  assert.ok(mjsFiles.length >= 8, `expected >= 8 .mjs files, got ${mjsFiles.length}`);
  for (const file of mjsFiles) {
    execFileSync(process.execPath, ['--check', file], { stdio: 'pipe' });
  }
  assert.equal(PLUGIN_VERSION, '3.1.0');
});

// 2. Zero UTF-8 BOM across entire deliverable
await runCase('encoding: zero UTF-8 BOM across all text files', () => {
  const checkedExts = new Set(['.mjs', '.js', '.json', '.ps1', '.md']);
  const files = walkFiles(PROJECT_ROOT).filter(f => checkedExts.has(extname(f).toLowerCase()));
  assert.ok(files.length > 0);
  for (const file of files) {
    const buf = readFileSync(file);
    const hasBom = buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf;
    assert.equal(hasBom, false, `BOM detected in ${file}`);
  }
});

// 3. Zero hardcoded local absolute paths inside package/
await runCase('hygiene: zero hardcoded local absolute paths in package/', () => {
  const files = walkFiles(PACKAGE_DIR);
  const forbiddenPatterns = [
    /(?<![A-Za-z0-9_])[A-Za-z]:[\\/]/,
    /\/Users\//i,
    /C:\/Users/i,
    /F:\//i,
  ];
  for (const file of files) {
    const content = readFileSync(file, 'utf8');
    for (const pattern of forbiddenPatterns) {
      assert.equal(
        pattern.test(content),
        false,
        `Hardcoded absolute path matched ${pattern} in ${file}`,
      );
    }
  }
});

// 4. Unified steno_ tool prefix redline (static + runtime)
await runCase('prefix-redline: all 6 tools use steno_ prefix and zero reme_ tools exist', async () => {
  const files = walkFiles(PACKAGE_DIR);
  for (const file of files) {
    const content = readFileSync(file, 'utf8');
    assert.equal(/\breme_[a-z0-9_]+\b/i.test(content), false, `Found forbidden reme_ tool identifier in ${file}`);
  }

  const tempBase = mkdtempSync(join(tmpdir(), 'steno-v31-prefix-'));
  try {
    const { ctx, registeredTools } = createMockCtx({ baseDir: tempBase });
    await apply(ctx, { endpoint: 'http://127.0.0.1:3457' }, { env: {} });
    const names = [...registeredTools.keys()];
    for (const expected of [
      TOOL_STENO_SEARCH,
      TOOL_STENO_FIND,
      TOOL_STENO_LIST,
      TOOL_STENO_LOAD,
      TOOL_STENO_WRITE,
      TOOL_STENO_HOT,
    ]) {
      assert.ok(names.includes(expected), `Missing expected tool: ${expected}`);
    }
    assert.equal(names.length, 6, `Expected 6 steno_ tools, got ${names.length}`);
    for (const toolName of names) {
      assert.match(toolName, /^steno_[a-z0-9_]+$/, `Tool name violates steno_ prefix: ${toolName}`);
    }
  } finally {
    rmSync(tempBase, { recursive: true, force: true });
  }
});

// 5. steno_search single-query contract
await runCase('steno_search: single query omits queries field and passes query/limit/min_score', async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, headers: init.headers, body: JSON.parse(init.body) });
    return {
      ok: true,
      status: 200,
      async json() {
        return { success: true, answer: 'single-hit-evidence', metadata: {} };
      },
    };
  };

  const { ctx, registeredTools } = createMockCtx();
  await apply(
    ctx,
    { endpoint: 'http://127.0.0.1:3457/', authToken: 'secret-token', hotEnabled: false },
    { fetchImpl, env: {} },
  );

  const tool = registeredTools.get(TOOL_STENO_SEARCH);
  const out = await tool.execute({ query: '  budget constraint  ', limit: 7, min_score: 0.2 }, {});
  assert.equal(out, 'single-hit-evidence');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'http://127.0.0.1:3457/search');
  assert.equal(calls[0].headers.Authorization, 'Bearer secret-token');
  assert.deepEqual(calls[0].body, {
    query: 'budget constraint',
    limit: 7,
    min_score: 0.2,
  });
  assert.equal('queries' in calls[0].body, false);
});

// 6. steno_search multi-query queries[] passthrough to context["queries"]
await runCase('steno_search: multi-query queries[] deduplicates, preserves q_0, enforces cap, passes context["queries"]', async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) });
    return {
      ok: true,
      status: 200,
      async json() {
        return { success: true, answer: 'multi-hit-evidence', metadata: { query_count: 4 } };
      },
    };
  };

  const { ctx, registeredTools } = createMockCtx();
  await apply(
    ctx,
    { endpoint: 'http://127.0.0.1:3457', maxQueries: 4, hotEnabled: false },
    { fetchImpl, env: {} },
  );

  const tool = registeredTools.get(TOOL_STENO_SEARCH);
  const out = await tool.execute(
    {
      query: '  primary question  ',
      queries: [
        'sub query A',
        'primary question',
        '   ',
        'sub query A',
        'sub query B',
        'sub query C',
        'sub query D',
      ],
      limit: 10,
    },
    {},
  );

  assert.equal(out, 'multi-hit-evidence');
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].body, {
    query: 'primary question',
    queries: ['primary question', 'sub query A', 'sub query B', 'sub query C'],
    limit: 10,
    min_score: 0,
  });
  assert.equal(calls[0].body.queries[0], calls[0].body.query, 'q_0 must equal primary query');

  const { payload: degraded } = buildSearchPayload('solo', { queries: ['solo', '  ', ''] });
  assert.equal('queries' in degraded, false);

  const errOut = await tool.execute({ query: 'primary', queries: 'not-an-array' }, {});
  assert.match(errOut, /Error: queries must be an array/);
  assert.equal(calls.length, 1);

  const trunc = normalizeQueries('a'.repeat(100), ['b'.repeat(100)], { maxQueryLength: 40 });
  assert.equal(trunc.query.length, 40);
  assert.equal(trunc.queries[1].length, 40);
});

// 7. steno_list / steno_load / steno_write contracts + path traversal guard + enableWriteTools switch
await runCase('file-tools: steno_list, steno_load, steno_write contracts & path traversal guards', async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    calls.push({ url, body });
    if (url.endsWith('/list')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            success: true,
            answer: '',
            metadata: { items: ['digest/preferences.md', 'daily/2026-12-25.md'] },
          };
        },
      };
    }
    if (url.endsWith('/load')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            success: true,
            answer: '# Preferences\nAlways keep diffs small.',
            metadata: { path: body.path, mtime: '2026-12-25T08:00:00Z', size: 38 },
          };
        },
      };
    }
    if (url.endsWith('/write') || url.endsWith('/save')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return { success: true, answer: `ok:${url.split('/').pop()}:${body.path}`, metadata: {} };
        },
      };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const { ctx, registeredTools } = createMockCtx();
  await apply(ctx, { endpoint: 'http://127.0.0.1:3457', hotEnabled: false }, { fetchImpl, env: {} });

  // steno_list
  const listTool = registeredTools.get(TOOL_STENO_LIST);
  const listed = await listTool.execute({ path: 'digest', recursive: true, sort_by: 'mtime', limit: 20 }, {});
  assert.equal(listed, 'digest/preferences.md\ndaily/2026-12-25.md');
  assert.equal(calls[0].url, 'http://127.0.0.1:3457/list');
  assert.equal(calls[0].body.path, 'digest');
  assert.equal(calls[0].body.sort_by, 'mtime');

  // steno_load
  const loadTool = registeredTools.get(TOOL_STENO_LOAD);
  const loaded = await loadTool.execute({ path: 'digest/preferences.md' }, {});
  assert.ok(loaded.includes('Always keep diffs small.'));
  assert.equal(calls[1].url, 'http://127.0.0.1:3457/load');
  assert.deepEqual(calls[1].body, { path: 'digest/preferences.md' });

  // steno_write -> structured markdown /write when name + description provided
  const writeTool = registeredTools.get(TOOL_STENO_WRITE);
  const written = await writeTool.execute(
    {
      path: 'digest/summary.md',
      name: 'Summary',
      description: 'Project summary note',
      content: 'Body text',
      metadata: { tags: ['steno'] },
    },
    {},
  );
  assert.equal(written, 'ok:write:digest/summary.md');
  assert.equal(calls[2].url, 'http://127.0.0.1:3457/write');
  assert.deepEqual(calls[2].body, {
    path: 'digest/summary.md',
    name: 'Summary',
    description: 'Project summary note',
    content: 'Body text',
    metadata: { tags: ['steno'] },
  });

  // steno_write -> verbatim /save when name/description omitted
  const saved = await writeTool.execute(
    {
      path: 'digest/summary.md',
      content: 'Updated body',
      expected_mtime: '2026-12-25T08:00:00Z',
    },
    {},
  );
  assert.equal(saved, 'ok:save:digest/summary.md');
  assert.equal(calls[3].url, 'http://127.0.0.1:3457/save');
  assert.deepEqual(calls[3].body, {
    path: 'digest/summary.md',
    content: 'Updated body',
    expected_mtime: '2026-12-25T08:00:00Z',
  });

  // Path traversal & dangerous extension blocking (must NEVER hit fetch)
  const callsBeforeGuard = calls.length;
  for (const badPath of [
    '../secret.md',
    'digest/../../etc/passwd.md',
    '/etc/passwd.md',
    '~/secret.md',
    'digest/malware.exe',
    'digest/script.js',
  ]) {
    const loadErr = await loadTool.execute({ path: badPath }, {});
    assert.match(loadErr, /^Error:/, `steno_load should reject ${badPath}`);
    const writeErr = await writeTool.execute({ path: badPath, content: 'x' }, {});
    assert.match(writeErr, /^Error:/, `steno_write should reject ${badPath}`);
  }
  const listTraversalErr = await listTool.execute({ path: '../outside' }, {});
  assert.match(listTraversalErr, /^Error:/);
  assert.throws(() => sanitizeRelativePath('a/./b.md'));
  assert.equal(calls.length, callsBeforeGuard, 'Blocked paths must never issue HTTP requests');

  // enableWriteTools: false removes steno_write
  const roMock = createMockCtx();
  await apply(
    roMock.ctx,
    { endpoint: 'http://127.0.0.1:3457', hotEnabled: false, enableWriteTools: false },
    { fetchImpl, env: {} },
  );
  assert.equal(roMock.registeredTools.has(TOOL_STENO_WRITE), false);
  assert.equal(roMock.registeredTools.has(TOOL_STENO_LIST), true);
  assert.equal(roMock.registeredTools.has(TOOL_STENO_LOAD), true);
});

// 8. Deduplicated query guidance (default only in steno_search, system prompt opt-in, unified customQueryGuide)
await runCase('query-guide: default only in steno_search (no duplicate system prompt), opt-in section, unified customQueryGuide', async () => {
  const tempRoot = mkdtempSync(join(tmpdir(), 'steno-v31-guide-'));
  const hotDir = join(tempRoot, 'hot');
  try {
    writeHotPools(hotDir, {
      rules: [{ id: 'R1', priority: 1, scene: 's', constraint: 'c', anchor: 'a' }],
      persona: [],
    });

    // 8a. Default state: enableQueryGuide=false -> ONLY steno-hot-layer attached, NO steno-query-guide
    const defaultMock = createMockCtx({ preset: 'ptc-lean' });
    await apply(defaultMock.ctx, { hotDir, language: 'zh' }, { env: {} });

    const searchDesc = defaultMock.registeredTools.get(TOOL_STENO_SEARCH).description;
    assert.ok(searchDesc.includes('queries'));
    assert.ok(searchDesc.includes('隐含前提'));
    assert.ok(searchDesc.includes('相对时间词'));
    assert.ok(searchDesc.includes('steno_find'), 'steno_search description should distinguish from steno_find');

    assert.equal(
      defaultMock.sections.some(s => s.name === QUERY_GUIDE_SECTION_NAME),
      false,
      'Default state must NOT attach steno-query-guide to system prompt',
    );
    const defaultHot = defaultMock.sections.find(s => s.name === HOT_SECTION_NAME);
    assert.ok(defaultHot, 'Default state must still attach steno-hot-layer');
    assert.equal(defaultHot.order, 10300);

    // 8b. Explicit opt-in enableQueryGuide: true attaches steno-query-guide alongside steno-hot-layer
    const optInMock = createMockCtx({ preset: 'ptc-lean' });
    await apply(optInMock.ctx, { hotDir, language: 'zh', enableQueryGuide: true }, { env: {} });
    const guideSection = optInMock.sections.find(s => s.name === QUERY_GUIDE_SECTION_NAME);
    assert.ok(guideSection, 'steno-query-guide section must attach when enableQueryGuide=true');
    assert.equal(guideSection.interpolate, false);
    const guideText = guideSection.text({ session: { id: 's1' }, agent: { ctx: {} } });
    assert.ok(guideText.includes('<steno-query-guide v="1">'));
    assert.ok(guideText.includes('steno_search'));
    assert.ok(guideText.includes('不预设该事实必然存在'));
    assert.ok(optInMock.sections.some(s => s.name === HOT_SECTION_NAME));

    // 8c. customQueryGuide unified single source (replaces steno_search description + enabled section, zero built-in conflict)
    const customDefaultMock = createMockCtx({ preset: 'ptc-lean' });
    await apply(
      customDefaultMock.ctx,
      { hotDir, customQueryGuide: 'CUSTOM_GUIDE_V2' },
      { env: {} },
    );
    assert.equal(
      customDefaultMock.registeredTools.get(TOOL_STENO_SEARCH).description,
      'CUSTOM_GUIDE_V2',
    );
    assert.equal(
      customDefaultMock.registeredTools.get(TOOL_STENO_SEARCH).description.includes('隐含前提'),
      false,
      'customQueryGuide must replace built-in guidance with zero conflict',
    );
    assert.equal(
      customDefaultMock.sections.some(s => s.name === QUERY_GUIDE_SECTION_NAME),
      false,
    );

    const customOptInMock = createMockCtx({ preset: 'ptc-lean' });
    await apply(
      customOptInMock.ctx,
      { hotDir, enableQueryGuide: true, customQueryGuide: 'CUSTOM_GUIDE_V2' },
      { env: {} },
    );
    assert.equal(
      customOptInMock.registeredTools.get(TOOL_STENO_SEARCH).description,
      'CUSTOM_GUIDE_V2',
    );
    const customSection = customOptInMock.sections.find(s => s.name === QUERY_GUIDE_SECTION_NAME);
    assert.equal(customSection.text({ session: { id: 's2' }, agent: { ctx: {} } }), 'CUSTOM_GUIDE_V2');
    const customHot = customOptInMock.sections.find(s => s.name === HOT_SECTION_NAME);
    assert.ok(customHot && customHot.text({ session: { id: 's2' }, agent: { ctx: {} } }).includes('[R1][P1]'));
  } finally {
    rmSync(tempRoot, { recursive: true, force: true });
  }
});

// 9. Hot-layer attachment: order 10300, interpolate: false, WeakMap snapshot, lastGood fallback, chat skip, steno_hot
await runCase('hot-layer: order 10300, interpolate:false, WeakMap snapshot, lastGood fallback, steno_hot', async () => {
  const tempRoot = mkdtempSync(join(tmpdir(), 'steno-v31-hot-'));
  const hotDir = join(tempRoot, 'hot');
  const evidenceDir = join(tempRoot, 'evidence');
  try {
    writeHotPools(hotDir, {
      rules: [
        {
          id: 'R1',
          priority: 1,
          scene: 'template {{must_not_interpolate}}',
          constraint: 'always verify evidence',
          anchor: 'test-anchor',
        },
      ],
      persona: [
        {
          id: 'U1',
          priority: 1,
          who: 'User',
          role: 'Engineer',
          taboo: 'Fabrication',
          focus: 'Precision',
        },
      ],
    });

    const { ctx, registeredTools, sections } = createMockCtx({ preset: 'ptc-lean' });
    await apply(
      ctx,
      { endpoint: 'http://127.0.0.1:3457', hotDir, evidenceDir },
      { env: {} },
    );

    const hotSection = sections.find(s => s.name === HOT_SECTION_NAME);
    assert.ok(hotSection);
    assert.equal(hotSection.order, 10300);
    assert.equal(hotSection.interpolate, false);

    const sessionA = { id: 'sess-A' };
    const textA1 = hotSection.text({ session: sessionA, agent: { ctx: {} } });
    assert.ok(textA1.includes('{{must_not_interpolate}}'));
    assert.ok(textA1.includes('[R1][P1]'));

    // Disk update: sessionA retains WeakMap snapshot; sessionB gets updated content
    writeHotPools(hotDir, {
      rules: [{ id: 'R2', priority: 1, scene: 'updated', constraint: 'updated', anchor: 'v2' }],
      persona: [],
    });
    assert.equal(hotSection.text({ session: sessionA, agent: { ctx: {} } }), textA1);
    const textB = hotSection.text({ session: { id: 'sess-B' }, agent: { ctx: {} } });
    assert.ok(textB.includes('[R2][P1]'));

    // Corrupt disk JSON: sessionC falls back to lastGood (textB)
    writeFileSync(join(hotDir, 'rules.json'), '{CORRUPTED_JSON', 'utf8');
    const textC = hotSection.text({ session: { id: 'sess-C' }, agent: { ctx: {} } });
    assert.equal(textC, textB);

    const hotTool = registeredTools.get(TOOL_STENO_HOT);
    assert.equal(await hotTool.execute({ refresh: true }), textB);

    // Evidence log written without BOM
    const traceBuf = readFileSync(join(evidenceDir, 'injections.jsonl'));
    assert.equal(traceBuf[0] === 0xef && traceBuf[1] === 0xbb && traceBuf[2] === 0xbf, false);

    // chat preset skips hot-layer and query-guide
    const chatMock = createMockCtx({ preset: 'chat' });
    writeHotPools(hotDir, {
      rules: [{ id: 'R3', priority: 1, scene: 's', constraint: 'c', anchor: 'a' }],
      persona: [],
    });
    await apply(chatMock.ctx, { endpoint: 'http://127.0.0.1:3457', hotDir }, { env: {} });
    for (const sec of chatMock.sections) {
      assert.equal(sec.text({ session: { id: 'sess-chat' }, agent: { ctx: {} } }), '');
    }
  } finally {
    rmSync(tempRoot, { recursive: true, force: true });
  }
});

// 10. Out-of-the-box zero-env auto-discovery, template dir initialization, Cordis Config schema, and quiet disable
await runCase('out-of-the-box: zero-env auto-discovery, template init, Cordis Config schema, quiet disable', async () => {
  // Cordis Config / schema exports
  assert.ok(Config && schema);
  assert.equal(Config, schema);
  const serialized = typeof Config.toJSON === 'function' ? Config.toJSON() : Config;
  assert.ok(serialized && typeof serialized === 'object');

  // Zero-env startup with ctx.baseDir -> auto-discovers <baseDir>/steno/hot & initializes empty templates
  const tempProfile = mkdtempSync(join(tmpdir(), 'steno-v31-ootb-'));
  try {
    const { ctx, sections, logs, provided } = createMockCtx({ baseDir: tempProfile });
    await apply(ctx, {}, { env: {} });

    const expectedHotDir = join(tempProfile, 'steno', 'hot');
    assert.equal(existsSync(join(expectedHotDir, 'rules.json')), true);
    assert.equal(existsSync(join(expectedHotDir, 'persona.json')), true);

    // Verify created template files are valid JSON and zero BOM
    for (const fname of ['rules.json', 'persona.json']) {
      const buf = readFileSync(join(expectedHotDir, fname));
      assert.equal(buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf, false);
      assert.deepEqual(JSON.parse(buf.toString('utf8')), []);
    }

    assert.equal(logs.error.length, 0);
    const service = provided.get('stenoMemory');
    assert.equal(service.getConfig().hotDir, expectedHotDir);
    assert.equal(service.getConfig().hotDirAutoDiscovered, true);

    const hotSection = sections.find(s => s.name === HOT_SECTION_NAME);
    assert.ok(hotSection, 'Auto-discovered hot-layer must attach out of the box');
    const rendered = hotSection.text({ session: { id: 'ootb-1' }, agent: { ctx: {} } });
    assert.ok(rendered.includes('<steno-hot v="1">'));

    // Three-tier priority: explicit config > STENO_* env > auto-discovered default
    const customDir = join(tempProfile, 'custom-hot');
    const envDir = join(tempProfile, 'env-hot');
    const cfgFromEnv = resolveConfig({}, { STENO_HOT_DIR: envDir, STENO_ENDPOINT: 'http://127.0.0.1:3461' }, { baseDir: tempProfile });
    assert.equal(cfgFromEnv.hotDir, envDir);
    assert.equal(cfgFromEnv.endpoint, 'http://127.0.0.1:3461');

    const cfgFromExplicit = resolveConfig(
      { hotDir: customDir, endpoint: 'http://127.0.0.1:3462' },
      { STENO_HOT_DIR: envDir, STENO_ENDPOINT: 'http://127.0.0.1:3461' },
      { baseDir: tempProfile },
    );
    assert.equal(cfgFromExplicit.hotDir, customDir);
    assert.equal(cfgFromExplicit.endpoint, 'http://127.0.0.1:3462');

    // Explicit quiet disable (autoDiscoverPaths: false without hotDir)
    const quietMock = createMockCtx({ baseDir: tempProfile });
    await apply(quietMock.ctx, { autoDiscoverPaths: false }, { env: {} });
    assert.equal(quietMock.sections.some(s => s.name === HOT_SECTION_NAME), false);
    assert.equal(quietMock.logs.error.length, 0);
  } finally {
    rmSync(tempProfile, { recursive: true, force: true });
  }
});

// 11. Real local HTTP server E2E for steno_find (/list + /load only, never /search, path traversal guard)
await runCase('steno_find: real local HTTP /list+/load multi-file keyword match, zero /search calls, path traversal guard', async () => {
  const files = {
    'digest/architecture.md': [
      '# Architecture Notes',
      'Steno v3 enforces a strict 4500 token budget.',
      'Gateway Token: K-9088 lives in Cabinet 7.',
      'Never leak secrets across zones.',
    ].join('\n'),
    'digest/preferences.md': [
      '# User Preferences',
      'Always write UTF-8 without BOM.',
      'Reference code k-9088 is also mentioned here in lowercase.',
    ].join('\n'),
    'daily/2026-12-25.md': [
      '# Daily Log',
      'Completed unified release integration.',
      'Verified K-9088 audit log in daily note.',
    ].join('\n'),
  };

  const httpLog = [];
  const server = createServer((req, res) => {
    const chunks = [];
    req.on('data', c => chunks.push(c));
    req.on('end', () => {
      const urlPath = req.url || '/';
      let body = {};
      try {
        body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
      } catch {
        body = {};
      }
      httpLog.push({ method: req.method, path: urlPath, body });

      res.setHeader('Content-Type', 'application/json');
      if (urlPath === '/list') {
        const prefix = body.path ? `${String(body.path).replace(/\/+$/, '')}/` : '';
        const items = Object.keys(files).filter(k => !prefix || k.startsWith(prefix));
        res.statusCode = 200;
        res.end(JSON.stringify({ success: true, answer: '', metadata: { items } }));
        return;
      }
      if (urlPath === '/load') {
        const target = body.path;
        if (Object.prototype.hasOwnProperty.call(files, target)) {
          res.statusCode = 200;
          res.end(
            JSON.stringify({
              success: true,
              answer: files[target],
              metadata: { path: target, size: files[target].length },
            }),
          );
          return;
        }
        res.statusCode = 404;
        res.end(JSON.stringify({ success: false, detail: 'not found' }));
        return;
      }
      // /search or any other endpoint must NEVER be invoked by steno_find
      res.statusCode = 403;
      res.end(JSON.stringify({ success: false, detail: `forbidden endpoint: ${urlPath}` }));
    });
  });

  await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const { port } = server.address();
  const endpoint = `http://127.0.0.1:${port}`;

  try {
    const { ctx, registeredTools } = createMockCtx();
    await apply(ctx, { endpoint, hotEnabled: false }, { env: {} });

    const findTool = registeredTools.get(TOOL_STENO_FIND);
    assert.ok(findTool, 'steno_find must be registered');

    // 11a. Case-insensitive multi-file match returns path + line numbers + context snippets
    const allOut = await findTool.execute({ keyword: 'K-9088' }, {});
    assert.ok(allOut.includes('[digest/architecture.md:L3]'), `Missing architecture match: ${allOut}`);
    assert.ok(allOut.includes('Cabinet 7'), `Missing snippet content: ${allOut}`);
    assert.ok(allOut.includes('[digest/preferences.md:L3]'), `Missing lowercase match: ${allOut}`);
    assert.ok(allOut.includes('[daily/2026-12-25.md:L3]'), `Missing daily match: ${allOut}`);

    // 11b. Case-sensitive match excludes lowercase k-9088
    const csOut = await findTool.execute({ keyword: 'K-9088', case_sensitive: true }, {});
    assert.ok(csOut.includes('[digest/architecture.md:L3]'));
    assert.ok(csOut.includes('[daily/2026-12-25.md:L3]'));
    assert.equal(csOut.includes('digest/preferences.md'), false, 'case_sensitive must exclude lowercase hit');

    // 11c. Subdirectory scoping (`path: "digest"`) excludes daily/
    const subOut = await findTool.execute({ keyword: 'K-9088', path: 'digest' }, {});
    assert.ok(subOut.includes('[digest/architecture.md:L3]'));
    assert.ok(subOut.includes('[digest/preferences.md:L3]'));
    assert.equal(subOut.includes('daily/2026-12-25.md'), false, 'path filter must exclude daily/');

    // 11d. max_matches cap
    const capOut = await findTool.execute({ keyword: 'K-9088', max_matches: 1 }, {});
    assert.ok(capOut.includes('showing 1 matches'));

    // 11e. Path traversal & absolute path guard (must NEVER hit HTTP server)
    const callsBeforeGuard = httpLog.length;
    for (const badPath of ['../outside', 'digest/../../etc', '/etc/passwd', '~/secret', 'C:/Windows']) {
      const errOut = await findTool.execute({ keyword: 'K-9088', path: badPath }, {});
      assert.match(errOut, /^Error:/, `steno_find must reject unsafe path: ${badPath}`);
    }
    const emptyKwErr = await findTool.execute({ keyword: '   ' }, {});
    assert.match(emptyKwErr, /^Error:/);
    assert.equal(httpLog.length, callsBeforeGuard, 'Blocked steno_find paths must never issue HTTP requests');

    // 11f. Verify strictly read-only /list + /load traffic and ZERO /search calls
    assert.ok(httpLog.length >= 4, 'Expected real HTTP requests to local stub server');
    assert.equal(
      httpLog.some(entry => entry.path === '/search'),
      false,
      'steno_find must NEVER call /search',
    );
    for (const entry of httpLog) {
      assert.ok(
        entry.path === '/list' || entry.path === '/load',
        `Unexpected endpoint called by steno_find: ${entry.path}`,
      );
    }
  } finally {
    await new Promise(resolveClose => server.close(resolveClose));
  }
});

const failed = results.filter(r => !r.ok);
console.log(`\nSummary: ${results.length - failed.length}/${results.length} passed`);
if (failed.length > 0) {
  for (const item of failed) {
    console.error(`\n--- ${item.name} ---\n${item.error}`);
  }
  process.exit(1);
}
