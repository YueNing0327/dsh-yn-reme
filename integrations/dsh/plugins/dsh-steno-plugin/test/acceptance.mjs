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
import { fileURLToPath, pathToFileURL } from 'node:url';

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

async function detectDefineToolRuntime() {
  try {
    const mod = await import('@deepseek-ai/dsh-tools');
    if (typeof mod.defineTool === 'function') return { hasRealDefineTool: true, ToolArgsError: mod.ToolArgsError };
  } catch (error) {
    if (error?.code === 'ERR_MODULE_NOT_FOUND' && process.resourcesPath) {
      try {
        const asarPath = join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai/dsh-tools/lib/index.js');
        const mod = await import(pathToFileURL(asarPath).href);
        if (typeof mod.defineTool === 'function') return { hasRealDefineTool: true, ToolArgsError: mod.ToolArgsError };
      } catch {
        // Fall through to passthrough mode.
      }
    }
  }
  return { hasRealDefineTool: false, ToolArgsError: null };
}

const { hasRealDefineTool, ToolArgsError } = await detectDefineToolRuntime();

function assertToolParameters(
  parameters,
  { required = [], optional = [], forbidden = [], types = {}, additionalProperties = {} },
  label,
) {
  assert.ok(parameters && typeof parameters === 'object', `${label}: parameters must be an object`);
  const props = hasRealDefineTool ? parameters.properties : parameters;
  const requiredList = hasRealDefineTool && Array.isArray(parameters.required) ? parameters.required : [];
  if (hasRealDefineTool) {
    assert.equal(parameters.type, 'object', `${label}: real defineTool parameters must be JSON Schema object`);
    assert.ok(props && typeof props === 'object', `${label}: real defineTool parameters must declare properties`);
  }
  const isRequired = field => (hasRealDefineTool ? requiredList.includes(field) : props[field]?.required === true);
  for (const field of required) {
    assert.ok(field in props, `${label}: missing parameter "${field}"`);
    assert.equal(isRequired(field), true, `${label}: "${field}" must be required`);
  }
  for (const field of optional) {
    assert.ok(field in props, `${label}: missing optional parameter "${field}"`);
    assert.equal(isRequired(field), false, `${label}: optional "${field}" must not be required`);
  }
  for (const field of forbidden) {
    assert.equal(field in props, false, `${label}: forbidden parameter "${field}" must not exist`);
    assert.equal(requiredList.includes(field), false, `${label}: forbidden "${field}" must not be required`);
  }
  for (const [field, expectedType] of Object.entries(types)) {
    assert.equal(props[field]?.type, expectedType, `${label}: "${field}" type mismatch`);
  }
  for (const [field, expectedAddl] of Object.entries(additionalProperties)) {
    assert.equal(props[field]?.additionalProperties, expectedAddl, `${label}: "${field}" additionalProperties mismatch`);
  }
}

async function assertInvalidToolArgs(
  invoke,
  { realMessagePattern, realViolations = [], passthroughPattern, label },
) {
  if (hasRealDefineTool) {
    await assert.rejects(
      async () => invoke(),
      error => {
        assert.equal(error?.name, 'ToolArgsError', `${label}: expected ToolArgsError, got ${error?.name}`);
        if (typeof ToolArgsError === 'function') assert.ok(error instanceof ToolArgsError);
        assert.equal(error?.code, 'INVALID_ARGS', `${label}: expected INVALID_ARGS`);
        assert.match(String(error?.message ?? ''), realMessagePattern, `${label}: unexpected message: ${error?.message}`);
        assert.ok(Array.isArray(error?.violations), `${label}: violations[] required`);
        for (const v of realViolations) {
          assert.ok(error.violations.includes(v), `${label}: missing violation ${v}`);
        }
        return true;
      },
    );
    return;
  }
  await assert.rejects(invoke, passthroughPattern, label);
}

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

function noteFixture(root, body) {
  const file = join(root, body.path);
  const header = ['---', 'name: ' + body.name, 'description: ' + body.description];
  for (const [key, value] of Object.entries(body.metadata || {})) {
    if (Array.isArray(value)) header.push(key + ':', ...value.map(item => '- ' + item));
    else header.push(key + ': ' + value);
  }
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, [...header, '---', '', body.content, ''].join('\n'), { flag: 'wx' });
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
  assert.equal(PLUGIN_VERSION, '3.2.1');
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
    // Backend environment names and wheel filenames are not tool registrations.
    assert.doesNotMatch(content, /(?:name\s*:|TOOL_\w+\s*=)\s*['"`]reme_\w+/i, file);
  }

  const tempBase = mkdtempSync(join(tmpdir(), 'steno-v31-prefix-'));
  try {
    const { ctx, registeredTools } = createMockCtx({ baseDir: tempBase });
    await apply(ctx, { endpoint: 'http://127.0.0.1:26095' }, { env: {} });
    const legacy = createMockCtx({ baseDir: tempBase });
    await apply(legacy.ctx, { hotEnabled: false }, { env: { STENO_ENABLE_LEGACY_REME_ALIAS: '1' } });
    assert.deepEqual([...legacy.registeredTools.keys()].sort(), [
      'reme_find', 'reme_hot', 'reme_list', 'reme_load', 'reme_search', 'reme_write',
    ]);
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
    { endpoint: 'http://127.0.0.1:26095/', authToken: 'secret-token', hotEnabled: false },
    { fetchImpl, env: {} },
  );

  const tool = registeredTools.get(TOOL_STENO_SEARCH);
  const out = await tool.execute({ query: '  budget constraint  ', limit: 7, min_score: 0.2 }, {});
  assert.equal(out, 'single-hit-evidence');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'http://127.0.0.1:26095/search');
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
        return { success: true, answer: 'multi-hit-evidence', metadata: { query_count: 3 } };
      },
    };
  };

  const { ctx, registeredTools } = createMockCtx();
  await apply(
    ctx,
    { endpoint: 'http://127.0.0.1:26095', maxQueries: 3, hotEnabled: false },
    { fetchImpl, env: {} },
  );

  const tool = registeredTools.get(TOOL_STENO_SEARCH);
  const out = await tool.execute(
    {
      query: '  primary question  ',
      queries: ['sub query A', 'sub query B'],
      limit: 10,
    },
    {},
  );

  assert.equal(out, 'multi-hit-evidence');
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].body, {
    query: 'primary question',
    queries: ['primary question', 'sub query A', 'sub query B'],
    limit: 10,
    min_score: 0,
  });
  assert.equal(calls[0].body.queries[0], calls[0].body.query, 'q_0 must equal primary query');

  const { payload: degraded } = buildSearchPayload('solo', { queries: ['solo', '  ', ''] });
  assert.equal('queries' in degraded, false);

  assertToolParameters(
    tool.parameters,
    {
      required: ['query'],
      optional: ['queries', 'limit', 'min_score'],
      types: {
        query: 'string',
        queries: 'array',
        limit: 'integer',
        min_score: 'number',
      },
    },
    'steno_search',
  );

  await assertInvalidToolArgs(
    () => tool.execute({ query: 'primary', queries: 'not-an-array' }, {}),
    {
      realMessagePattern: /invalid arguments:.*"queries" must be an array/,
      realViolations: ['"queries" must be an array'],
      passthroughPattern: /Invalid queries/,
      label: 'steno_search non-array queries',
    },
  );
  await assertInvalidToolArgs(
    () => tool.execute({}, {}),
    {
      realMessagePattern: /invalid arguments:.*missing required property "query"/,
      realViolations: ['missing required property "query"'],
      passthroughPattern: /query cannot be empty/,
      label: 'steno_search missing query',
    },
  );
  await assert.rejects(tool.execute({ query: '   ' }, {}), /Invalid query/);
  for (const queries of [[], ['a', 'b', 'c'], ['  ']]) {
    await assert.rejects(tool.execute({ query: 'q', queries }), /Invalid queries/);
  }
  assert.deepEqual(normalizeQueries('q', ['q', 'a', 'a', 'b', 'c']).queries, ['q', 'a', 'b']);
  assert.equal(calls.length, 1);

  const trunc = normalizeQueries('a'.repeat(100), ['b'.repeat(100)], { maxQueryLength: 40 });
  assert.equal(trunc.query.length, 40);
  assert.equal(trunc.queries[1].length, 40);
});

// 7. steno_list / steno_load / steno_write (create-only /write_create_only, zero /save) + path traversal guards
await runCase('file-tools: steno_list, steno_load, steno_write create-only (/write_create_only, 0 /save) & guards', async () => {
  // Static assertion: ZERO calls or references to /save inside dsh-steno-plugin/package/
  const packageFiles = walkFiles(PACKAGE_DIR);
  for (const file of packageFiles) {
    const content = readFileSync(file, 'utf8');
    assert.equal(
      /\/save\b|request\s*\(\s*['"]save['"]/i.test(content),
      false,
      `Forbidden /save reference found in ${file}`,
    );
  }

  const workspaceDir = mkdtempSync(join(tmpdir(), 'steno-note-'));
  mkdirSync(join(workspaceDir, 'control'));
  try {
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
              answer: body.path === 'digest/preferences.md' ? '# Preferences\nAlways keep diffs small.'
                : readFileSync(join(workspaceDir, body.path), 'utf8'),
              metadata: { path: body.path, mtime: '2026-12-25T08:00:00Z', size: 38 },
            };
          },
        };
      }
      if (url.endsWith('/write_create_only')) {
        noteFixture(workspaceDir, body);
        return {
          ok: true,
          status: 200,
          async json() {
            const metadata = body.path === 'notes/new.md'
              ? { indexed: false, index_skip_reason: 'outside_watch_rules' }
              : body.path === 'daily/new.MD' ? { indexed: true, index_skip_reason: null } : {};
            return { success: true, answer: `ok:write_create_only:${body.path}`, metadata };
          },
        };
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const { ctx, registeredTools } = createMockCtx();
    await apply(ctx, { workspaceDir, endpoint: 'http://127.0.0.1:26095', hotEnabled: false }, { fetchImpl, env: {} });

    // steno_list
    const listTool = registeredTools.get(TOOL_STENO_LIST);
    const listed = await listTool.execute({ path: 'digest', recursive: true, sort_by: 'mtime', limit: 20 }, {});
    assert.equal(listed, 'digest/preferences.md\ndaily/2026-12-25.md');
    assert.equal(calls[0].url, 'http://127.0.0.1:26095/list');
    assert.equal(calls[0].body.path, 'digest');
    assert.equal(calls[0].body.sort_by, 'mtime');

    // steno_load
    const loadTool = registeredTools.get(TOOL_STENO_LOAD);
    assertToolParameters(
      loadTool.parameters,
      {
        required: ['path'],
        types: { path: 'string' },
      },
      'steno_load',
    );
    const loaded = await loadTool.execute({ path: 'digest/preferences.md' }, {});
    assert.ok(loaded.includes('Always keep diffs small.'));
    assert.equal(calls[1].url, 'http://127.0.0.1:26095/load');
    assert.deepEqual(calls[1].body, { path: 'digest/preferences.md' });

    // steno_write -> create-only /write_create_only with full metadata passthrough
    const writeTool = registeredTools.get(TOOL_STENO_WRITE);
    assertToolParameters(
      writeTool.parameters,
      {
        optional: ['title', 'summary', 'path', 'name', 'description', 'content', 'metadata'],
        forbidden: ['expected_mtime'],
        types: {
          path: 'string',
          name: 'string',
          description: 'string',
          content: 'string',
          metadata: 'object',
        },
        additionalProperties: {
          metadata: true,
        },
      },
      'steno_write',
    );

    const correctionMeta = {
      supersedes_ids: ['digest/summary-v1.md'],
      five4_op: 'correct',
      five4_target: 'digest/summary-v1.md',
      five4_item: 'budget',
      event_type: 'correction',
      date_clue_text: '[2026-12-25] Budget updated',
    };
    const written = await writeTool.execute(
      {
        path: 'digest/summary-v2.md',
        name: 'Summary v2',
        description: 'Corrected project summary note',
        content: 'Updated budget is 150,000 CNY.',
        metadata: correctionMeta,
      },
      {},
    );
    assert.equal(JSON.parse(written).verified, true);
    assert.equal(JSON.parse(written).indexed, null);
    assert.equal(calls[3].url, 'http://127.0.0.1:26095/load');
    assert.equal(calls[3].body.path, 'digest/summary-v2.md');
    assert.equal(calls[2].url, 'http://127.0.0.1:26095/write_create_only');
    assert.deepEqual(calls[2].body, {
      path: 'digest/summary-v2.md',
      name: 'Summary v2',
      description: 'Corrected project summary note',
      content: 'Updated budget is 150,000 CNY.',
      metadata: correctionMeta,
    });

    assert.match(writeTool.description, /digest\/.*daily\//);
    const note = { name: 'New', description: 'A note', content: 'Hello' };
    const outside = JSON.parse(await writeTool.execute({ ...note, path: 'notes/new.md' }));
    assert.equal(outside.indexed, false);
    assert.equal(outside.index_skip_reason, 'outside_watch_rules');
    assert.equal(JSON.parse(await writeTool.execute({ ...note, content: 'Other', path: 'daily/new.MD' })).indexed, true);

    const shorthand = { title: 'Title', summary: 'First compact note' };
    const compact = JSON.parse(await writeTool.execute(shorthand));
    assert.ok(compact.created && compact.verified);
    assert.equal(JSON.parse(await writeTool.execute(shorthand)).created, false);
    assert.equal(calls.filter(call => call.url.endsWith('/write_create_only')).length, 4);

    // The native DSH parameter layer cannot express these alternative forms.
    // The core must reject partial or mixed shapes before issuing any request.
    const callsBeforeValidation = calls.length;
    for (const omit of ['path', 'name', 'description', 'content']) {
      const incomplete = { ...note, path: 'digest/missing.md' };
      delete incomplete[omit];
      await assert.rejects(writeTool.execute(incomplete), /Provide title/);
    }
    await assert.rejects(writeTool.execute({ ...shorthand, path: 'digest/mixed.md' }), /Provide title/);
    await assert.rejects(writeTool.execute({ ...shorthand, summary: 'password=not-a-secret' }), /credential/);
    for (const path of ['digest/plain.markdown', 'digest/plain.MARKDOWN', 'digest/plain', 'digest/plain.txt']) {
      await assert.rejects(writeTool.execute({ ...note, path }), /unsupported file extension/i);
    }
    await assert.rejects(writeTool.execute({ ...note, path: 'digest/summary.md', name: ' ' }), /Invalid name/);
    await assert.rejects(writeTool.execute({ ...note, path: 'digest/summary.md', description: ' ' }), /Invalid description/);
    await assertInvalidToolArgs(() => loadTool.execute({}, {}), {
      realMessagePattern: /invalid arguments:.*missing required property "path"/,
      realViolations: ['missing required property "path"'],
      passthroughPattern: /path cannot be empty/i,
      label: 'steno_load missing path',
    });

    // Path traversal & dangerous extension blocking (must NEVER hit fetch)
    for (const badPath of [
      '../secret.md',
      'digest/../../etc/passwd.md',
      '/etc/passwd.md',
      '~/secret.md',
      'digest/malware.exe',
      'digest/script.js',
    ]) {
      await assert.rejects(loadTool.execute({ path: badPath }), /path|extension/i);
      await assert.rejects(writeTool.execute({ ...note, path: badPath }), /path|extension/i);
    }
    await assert.rejects(listTool.execute({ path: '../outside' }), /path traversal/i);
    assert.throws(() => sanitizeRelativePath('a/./b.md'));
    assert.equal(calls.length, callsBeforeValidation, 'Blocked paths and invalid write calls must never issue HTTP requests');

    // enableWriteTools: false removes steno_write
    const roMock = createMockCtx();
    await apply(
      roMock.ctx,
      { endpoint: 'http://127.0.0.1:26095', hotEnabled: false, enableWriteTools: false },
      { fetchImpl, env: {} },
    );
    assert.equal(roMock.registeredTools.has(TOOL_STENO_WRITE), false);
    assert.equal(roMock.registeredTools.has(TOOL_STENO_LIST), true);
    assert.equal(roMock.registeredTools.has(TOOL_STENO_LOAD), true);
  } finally {
    rmSync(workspaceDir, { recursive: true, force: true });
  }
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

    // 8c. Operator notes supplement, never replace, the default guidance.
    const customDefaultMock = createMockCtx({ preset: 'ptc-lean' });
    await apply(
      customDefaultMock.ctx,
      { hotDir, customQueryGuide: 'CUSTOM_GUIDE_V2' },
      { env: {} },
    );
    const augmented = searchDesc + '\nCUSTOM_GUIDE_V2';
    assert.equal(customDefaultMock.registeredTools.get(TOOL_STENO_SEARCH).description, augmented);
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
      augmented,
    );
    const customSection = customOptInMock.sections.find(s => s.name === QUERY_GUIDE_SECTION_NAME);
    assert.ok(customSection.text({ session: { id: 's2' }, agent: { ctx: {} } }).includes(augmented));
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
      { endpoint: 'http://127.0.0.1:26095', hotDir, evidenceDir },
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
    await assert.rejects(hotTool.execute({}), /Invalid Steno response or file/);
    writeHotPools(hotDir, { rules: [{ id: 'R2', priority: 1, scene: 'updated', constraint: 'updated', anchor: 'v2' }], persona: [] });
    assert.equal(JSON.parse(await hotTool.execute({ query: 'R2' })).rules[0].constraint, 'updated');
    assert.deepEqual(JSON.parse(await hotTool.execute({ query: 'R1' })).rules, []);

    // Evidence log written without BOM
    const traceBuf = readFileSync(join(evidenceDir, 'injections.jsonl'));
    assert.equal(traceBuf[0] === 0xef && traceBuf[1] === 0xbb && traceBuf[2] === 0xbf, false);

    // chat preset skips hot-layer and query-guide
    const chatMock = createMockCtx({ preset: 'chat' });
    writeHotPools(hotDir, {
      rules: [{ id: 'R3', priority: 1, scene: 's', constraint: 'c', anchor: 'a' }],
      persona: [],
    });
    await apply(chatMock.ctx, { endpoint: 'http://127.0.0.1:26095', hotDir }, { env: {} });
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
    const cfgFromEnv = resolveConfig({}, { STENO_HOT_DIR: envDir, STENO_ENDPOINT: 'http://127.0.0.1:26981' }, { baseDir: tempProfile });
    assert.equal(cfgFromEnv.hotDir, envDir);
    assert.equal(cfgFromEnv.endpoint, 'http://127.0.0.1:26981');

    const cfgFromExplicit = resolveConfig(
      { hotDir: customDir, endpoint: 'http://127.0.0.1:26982' },
      { STENO_HOT_DIR: envDir, STENO_ENDPOINT: 'http://127.0.0.1:26981' },
      { baseDir: tempProfile },
    );
    assert.equal(cfgFromExplicit.hotDir, customDir);
    assert.equal(cfgFromExplicit.endpoint, 'http://127.0.0.1:26982');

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
    assertToolParameters(
      findTool.parameters,
      {
        required: ['keyword'],
        optional: ['path', 'case_sensitive', 'max_matches'],
        types: {
          keyword: 'string',
          path: 'string',
          case_sensitive: 'boolean',
          max_matches: 'integer',
        },
      },
      'steno_find',
    );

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
    assert.match(capOut, /truncated; scanned/);
    assert.equal(capOut.match(/:L\d+\]/g).length, 1);

    // 11e. Path traversal & absolute path guard (must NEVER hit HTTP server)
    const callsBeforeGuard = httpLog.length;
    for (const badPath of ['../outside', 'digest/../../etc', '/etc/passwd', '~/secret', 'C:/Windows']) {
      await assert.rejects(findTool.execute({ keyword: 'K-9088', path: badPath }), /path/i);
    }
    await assert.rejects(findTool.execute({ keyword: '   ' }), /Invalid keyword/);
    await assertInvalidToolArgs(
      () => findTool.execute({}, {}),
      {
        realMessagePattern: /invalid arguments:.*missing required property "keyword"/,
        realViolations: ['missing required property "keyword"'],
        passthroughPattern: /keyword cannot be empty/i,
        label: 'steno_find missing keyword',
      },
    );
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

// 12. Real local HTTP server E2E for steno_write (/write_create_only, metadata passthrough, 409/already_exists)
await runCase('steno_write: real local HTTP /write_create_only E2E, metadata passthrough, 409/already_exists non-overwrite', async () => {
  const workspaceDir = mkdtempSync(join(tmpdir(), 'steno-http-write-'));
  mkdirSync(join(workspaceDir, 'control'));
  const store = new Map([['notes/race.md', { content: 'other writer' }]]);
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

      if (urlPath === '/load') {
        const answer = body.path === 'notes/tamper.md' ? 'mismatch' : readFileSync(join(workspaceDir, body.path), 'utf8');
        res.end(JSON.stringify({ success: true, answer, metadata: { path: body.path } }));
        return;
      }
      if (urlPath === '/write_create_only') {
        const target = body.path;
        if (store.has(target)) {
          res.statusCode = 409;
          res.end(
            JSON.stringify({
              success: false,
              answer: `Error: file already exists: ${target} (create-only mode forbids overwriting)`,
              metadata: { error_code: 'already_exists', path: target },
            }),
          );
          return;
        }
        noteFixture(workspaceDir, body);
        store.set(target, body);
        res.statusCode = 200;
        res.end(
          JSON.stringify({
            success: true,
            answer: `Wrote ${target} (${String(body.content || '').length} bytes)`,
            metadata: { path: target },
          }),
        );
        return;
      }

      res.statusCode = 403;
      res.end(JSON.stringify({ success: false, detail: `forbidden endpoint: ${urlPath}` }));
    });
  });

  await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const { port } = server.address();
  const endpoint = `http://127.0.0.1:${port}`;

  try {
    const { ctx, registeredTools } = createMockCtx();
    await apply(ctx, { workspaceDir, endpoint, hotEnabled: false }, { env: {} });
    const writeTool = registeredTools.get(TOOL_STENO_WRITE);

    // 12a. First write succeeds
    const r1 = await writeTool.execute(
      {
        path: 'notes/v1.md',
        name: 'Budget v1',
        description: 'Initial budget',
        content: 'Budget is 100k.',
      },
      {},
    );
    assert.ok(JSON.parse(r1).created && JSON.parse(r1).verified, `Unexpected r1: ${r1}`);
    assert.equal(store.get('notes/v1.md').content, 'Budget is 100k.');

    // 12b. Both known conflicts and a server-side race are refused.
    const update = { name: 'Budget v1 overwrite', description: 'Overwrite attempt', content: 'Tampered 999k.' };
    await assert.rejects(writeTool.execute({ ...update, path: 'notes/v1.md' }), /differs|unsafe/);
    await assert.rejects(writeTool.execute({ ...update, path: 'notes/race.md' }), /409.*already exists/i);
    assert.equal(store.get('notes/v1.md').content, 'Budget is 100k.');
    assert.equal(store.get('notes/race.md').content, 'other writer');
    await assert.rejects(writeTool.execute({ ...update, path: 'notes/tamper.md' }), /unverified/);

    // 12c. Follow-up correction summary at new path passes full metadata cleanly
    const meta = {
      supersedes_ids: ['notes/v1.md'],
      five4_op: 'correct',
      five4_target: 'notes/v1.md',
      five4_item: 'budget',
      event_type: 'correction',
    };
    const r2 = await writeTool.execute(
      {
        path: 'notes/v2.md',
        name: 'Budget v2',
        description: 'Corrected budget',
        content: 'Budget corrected to 150k.',
        metadata: meta,
      },
      {},
    );
    assert.ok(JSON.parse(r2).created && JSON.parse(r2).verified, `Unexpected r2: ${r2}`);
    assert.deepEqual(store.get('notes/v2.md').metadata, meta);
    assert.equal(store.get('notes/v1.md').content, 'Budget is 100k.');

    // 12d. Only create-only and verification loads, never /save or /write.
    assert.deepEqual(httpLog.map(entry => entry.path), [
      '/write_create_only', '/load', '/write_create_only',
      '/write_create_only', '/load', '/write_create_only', '/load',
    ]);
  } finally {
    rmSync(workspaceDir, { recursive: true, force: true });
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
