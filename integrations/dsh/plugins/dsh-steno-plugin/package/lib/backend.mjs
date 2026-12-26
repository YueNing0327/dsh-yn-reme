import { spawn, spawnSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import {
  closeSync, existsSync, lstatSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { verifyToken } from './space-plan.mjs';
import { createHostModel } from './host-model-bridge.mjs';

const packageDir = fileURLToPath(new URL('../../../../', import.meta.url));
const worker = fileURLToPath(new URL('managed_backend.py', import.meta.url));
const windows = process.platform === 'win32';
const preparing = new Map();

function privatePath(file, directory = false) {
  const info = lstatSync(file, { throwIfNoEntry: false });
  if (info && !(directory ? info.isDirectory() : info.isFile() && info.nlink === 1)) {
    throw new Error(`Invalid or redirected managed path: ${file}`);
  }
  return file;
}

function launch(executable, args, cwd, env, logFile, spawnImpl, bootstrap = false) {
  const log = openSync(privatePath(logFile), 'a', 0o600);
  let child;
  try {
    child = spawnImpl(executable, args, {
      cwd, env, windowsHide: true, detached: !windows,
      stdio: bootstrap ? ['ignore', log, log] : ['pipe', 'pipe', log],
    });
  } finally {
    closeSync(log);
  }
  let stopped = false;
  const exited = new Promise((resolve) => {
    const finish = (code) => {
      stopped = true;
      // On Windows the venv launcher can exit before its Python child.
      child.stdin?.end();
      resolve(code);
    };
    child.once('error', (error) => finish(error.code || 'spawn error'));
    child.once('exit', (code, signal) => finish(code ?? signal));
  });
  function assertRunning() {
    if (stopped || !child.pid) throw new Error(`Backend not running; see ${logFile}`);
  }
  async function stop() {
    // The pipe doubles as a parent-death signal. Never kill by saved PID or by port.
    child.stdin?.end();
    const timer = setTimeout(() => {
      if (stopped || !child.pid) return;
      if (windows) {
        const result = spawnSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], {
          stdio: 'ignore', windowsHide: true,
        });
        if (result.status !== 0) child.kill();
      } else {
        try { process.kill(-child.pid, 'SIGKILL'); } catch { child.kill('SIGKILL'); }
      }
    }, bootstrap ? 0 : 10000);
    try {
      await exited;
    } finally {
      clearTimeout(timer);
    }
  }
  return { child, assertRunning, exited, stop };
}

async function bootstrapRuntime(rootDir, env, spawnImpl, signal) {
  const wheelDir = join(packageDir, 'vendor', 'wheels');
  const wheel = existsSync(wheelDir) && readdirSync(wheelDir).sort().reverse().find(name => /^reme_ai-.*\.whl$/.test(name));
  if (!wheel) throw new Error('Missing bundled Steno wheel. Install the complete plugin or set STENO_PYTHON.');
  const script = fileURLToPath(new URL('managed_runtime.py', import.meta.url));
  const local = (!env.EMBEDDING_BACKEND || env.EMBEDDING_BACKEND === 'local_hf')
    && !/^(0|no|false|off)$/i.test(env.STENO_EMBEDDING_ENABLED);
  const signature = createHash('sha256').update(readFileSync(join(wheelDir, wheel)))
    .update(JSON.stringify(local ? [env.STENO_MODEL_CACHE_DIR, env.STENO_LOCAL_EMBEDDING_MODEL] : [])).digest('hex');
  mkdirSync(rootDir, { recursive: true });
  const marker = privatePath(join(rootDir, '.steno-runtime'));
  privatePath(join(rootDir, '.steno-install.lock'));
  const venv = privatePath(join(rootDir, '.venv'), true);
  if (existsSync(venv) && !existsSync(marker)) {
    throw new Error('Existing .venv is not a Steno runtime; set STENO_PYTHON or select a different runtime root');
  }
  const python = join(rootDir, '.venv', windows ? 'Scripts/python.exe' : 'bin/python');
  if (existsSync(python) && existsSync(marker) && readFileSync(marker, 'utf8') === signature) return python;

  const args = ['-I', '-B', '-X', 'utf8', script, join(wheelDir, wheel), signature, local ? '1' : '0'];
  const candidates = windows ? ['py.exe', 'python.exe'] : ['python3', 'python'];
  const embedded = [
    process.resourcesPath && join(process.resourcesPath, 'runtime', 'primary-runtime'),
    env.DSH_INSTALL_DIR && join(env.DSH_INSTALL_DIR, 'resources', 'runtime', 'primary-runtime'),
    env.LOCALAPPDATA && join(env.LOCALAPPDATA, 'dsh-runtimes', 'dsh-primary-runtime'),
  ];
  for (const dir of embedded.filter(Boolean)) {
    const exe = join(dir, 'dependencies', 'python', windows ? 'python.exe' : 'bin/python3');
    if (existsSync(exe)) candidates.unshift(exe);
  }
  const log = join(rootDir, 'steno-bootstrap.log');
  for (const executable of candidates) {
    signal?.throwIfAborted();
    const command = executable === 'py.exe' ? ['-3', ...args] : args;
    const setup = launch(executable, command, rootDir, env, log, spawnImpl, true);
    const cancel = () => { void setup.stop(); };
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      const code = await setup.exited;
      signal?.throwIfAborted();
      if (code === 'ENOENT' || code === 78) continue;
      if (code !== 0 || !existsSync(python)) throw new Error(`Steno runtime setup failed (${code}); see ${log}`);
      return python;
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  }
  throw new Error('Steno requires Python 3.11+ with venv; install Python or set STENO_PYTHON');
}

function resolvePython(rootDir, env, spawnImpl, signal) {
  if (env.STENO_PYTHON) {
    if (!isAbsolute(env.STENO_PYTHON) || !existsSync(env.STENO_PYTHON)) {
      throw new Error('STENO_PYTHON must be an existing absolute Python executable');
    }
    return env.STENO_PYTHON;
  }
  // A manually bootstrapped legacy venv remains user-owned.
  const bin = join(rootDir, '.venv', windows ? 'Scripts' : 'bin');
  const python = join(bin, windows ? 'python.exe' : 'python');
  if (!existsSync(join(rootDir, '.steno-runtime')) && existsSync(python) && existsSync(join(bin, windows ? 'reme.exe' : 'reme'))) {
    return python;
  }
  if (!preparing.has(rootDir)) {
    preparing.set(rootDir, bootstrapRuntime(rootDir, env, spawnImpl, signal).finally(() => preparing.delete(rootDir)));
  }
  return preparing.get(rootDir);
}

async function waitReady(processHandle, space, token, fetchImpl, signal) {
  signal.throwIfAborted();
  let buffer = '';
  const listening = new Promise(resolve => {
    processHandle.child.stdout.on('data', chunk => {
      buffer = (buffer + chunk).slice(-4096);
      if (/(^|\n)STENO_LISTENING\r?\n/.test(buffer)) resolve();
    });
  });
  const aborted = new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  });
  await Promise.race([listening, aborted]);
  for (;;) {
    signal.throwIfAborted();
    let response;
    try {
      response = await fetchImpl(`${space.endpoint}/health_check`, {
        method: 'POST', redirect: 'error', signal, body: '{}',
        headers: { 'Content-Type': 'application/json', 'X-ReMe-API-Token': token },
      });
    } catch {
      // Uvicorn starts listening only after Application.start() recovers the index.
      await delay(150, undefined, { signal });
      continue;
    }
    if (!response.ok) throw new Error(`Backend health_check HTTP ${response.status}`);
    const body = await response.json();
    if (!body.success || !body.metadata?.health?.healthy) throw new Error('Unhealthy Steno backend');
    return;
  }
}

function recordPid(file, pid) {
  // The authenticated child now holds managed.lock. An interrupted host may
  // have left an old launcher number here; the diagnostic never owns a process.
  if (existsSync(file)) {
    const previous = lstatSync(file);
    if (!previous.isFile() || previous.nlink !== 1 || previous.size > 32 || !/^\d+$/.test(readFileSync(file, 'utf8').trim())) {
      throw new Error('Refusing to overwrite an unexpected managed PID file');
    }
  }
  const temp = file + '.' + randomUUID();
  writeFileSync(temp, `${pid}\n`, { flag: 'wx', mode: 0o600 });
  try {
    renameSync(temp, file);
  } finally {
    if (existsSync(temp)) unlinkSync(temp);
  }
}

/** Only an explicitly managed space can own this handle. External endpoints are never adopted. */
export async function startBackend(space, {
  rootDir, homeDir, env = process.env, logger, signal, ctx, spawnImpl = spawn, fetchImpl = globalThis.fetch,
}) {
  const endpoint = new URL(space.endpoint);
  if (!space.managed || endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1'
      || endpoint.origin !== space.endpoint || !endpoint.port) {
    throw new Error('Managed backend requires a loopback HTTP endpoint with a port');
  }
  signal?.throwIfAborted();
  const shared = {
    ...env,
    STENO_MODEL_CACHE_DIR: env.STENO_MODEL_CACHE_DIR || join(homeDir, '.cache', 'steno', 'models'),
    PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', PYTHONDONTWRITEBYTECODE: '1',
  };
  const python = await resolvePython(rootDir, shared, spawnImpl, signal);
  signal?.throwIfAborted();
  const token = space.tokenDigest ? verifyToken(space) : readFileSync(privatePath(space.tokenFile), 'utf8').trim();
  if (token.length < 32 || /[\r\n]/.test(token)) throw new Error('Managed backend requires a valid instance token');
  const settings = {
    workspace: space.legacy ? space.dataDir : join(space.dataDir, 'memory'),
    port: Number(endpoint.port),
    autoDreamEnabled: space.autoDreamEnabled === true,
    dreamCron: space.dreamCron || '0 23 * * *',
    llmConfigured: Boolean(env.LLM_API_KEY?.trim() || env.LLM_BASE_URL?.trim() || env.LLM_BACKEND === 'ollama'),
  };
  const childEnv = {
    ...shared,
    REME_API_TOKEN: token, REME_DESKTOP_HOME: space.dataDir,
    REME_STENO_V3: env.REME_STENO_V3 ?? '1', REME_STENO_V3_R4: env.REME_STENO_V3_R4 ?? '1',
    STENO_DUE_INDEX_ENABLED: env.STENO_DUE_INDEX_ENABLED ?? '1',
    HF_HOME: shared.STENO_MODEL_CACHE_DIR, HF_HUB_OFFLINE: '1', TRANSFORMERS_OFFLINE: '1',
    NO_PROXY: [env.NO_PROXY, 'localhost,127.0.0.1,::1'].filter(Boolean).join(','),
  };
  const control = privatePath(join(space.dataDir, 'control'), true);
  mkdirSync(control, { recursive: true });
  const log = join(control, 'backend.log');
  privatePath(join(control, 'managed.lock'));
  privatePath(settings.workspace, true);
  for (const name of ['daily', 'digest', 'metadata', 'session', 'mem_session', 'resource']) {
    privatePath(join(settings.workspace, name), true);
  }
  const hostModel = settings.llmConfigured ? undefined : createHostModel(ctx, space);
  if (hostModel) {
    // The worker has no account, no host API key and no provider URL. Only
    // the original auto_memory request can drive a model exchange.
    settings.hostModel = true;
    settings.autoDreamEnabled = false;
    Object.assign(childEnv, {
      LLM_BACKEND: 'openai', LLM_MODEL_NAME: 'steno-host', LLM_API_KEY: 'in-process',
      LLM_BASE_URL: 'http://steno.invalid/v1', STENO_LLM_STREAM: '0',
    });
  } else if (!settings.llmConfigured && (space.autoMemoryEnabled || space.autoDreamEnabled)) {
    logger?.warn?.(`Steno [${space.id}] auto memory will remain queued and dreaming paused: configure LLM_BASE_URL or LLM_API_KEY`);
  }
  const args = ['-I', '-B', '-X', 'utf8', worker, JSON.stringify(settings)];
  let handle;
  try {
    handle = launch(python, args, space.dataDir, childEnv, log, spawnImpl);
  } catch (error) {
    hostModel?.dispose();
    throw error;
  }
  const pid = handle.child.pid;
  const pidFile = join(space.dataDir, 'steno-managed.pid');
  const lifetime = new AbortController();
  let ownsPidFile = false;
  handle.exited.then(code => {
    hostModel?.dispose();
    lifetime.abort(new Error(`Backend exited (${code}); see ${log}`));
    try {
      if (ownsPidFile && readFileSync(pidFile, 'utf8').trim() === String(pid)) unlinkSync(pidFile);
    } catch { /* The PID file is diagnostic only. */ }
  });
  const signals = [lifetime.signal, AbortSignal.timeout(120000)];
  if (signal) signals.push(signal);
  try {
    await waitReady(handle, space, token, fetchImpl, AbortSignal.any(signals));
    await hostModel?.ready;
    handle.assertRunning();
    recordPid(pidFile, pid);
    ownsPidFile = true;
    logger?.info?.(`Steno [${space.id}] managed backend ready (pid=${pid})`);
    return {
      pid, dispose: handle.stop, assertRunning: handle.assertRunning, hostModel,
      dreamEnabled: settings.autoDreamEnabled && settings.llmConfigured,
      get llmConfigured() { return hostModel?.configured ?? settings.llmConfigured; },
    };
  } catch (error) {
    await handle.stop();
    throw error.name === 'AbortError' && error.cause ? error.cause : error;
  }
}
