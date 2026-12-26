import { basename, isAbsolute, parse, resolve } from 'node:path';

// DSH Desktop owns the catalog; the current tab is renderer-local. Never
// infer it from the latest session or use a path supplied by the renderer.
function directory(input) {
  if (typeof input !== 'string' || !isAbsolute(input) || input.includes('\0')) return null;
  if (process.platform === 'win32' && parse(input).root.length === 1) return null;
  if (input.split(/[\\/]/).includes('..')) return null;
  return resolve(input);
}

function pathKey(path) {
  return process.platform === 'win32' ? path.toLowerCase() : path;
}

function hostRows(ctx) {
  try {
    const registry = ctx.get ? ctx.get('workspaceRegistry') : ctx.workspaceRegistry;
    return registry?.list?.() ?? [];
  } catch {
    // Older hosts do not mount workspaceRegistry. Never read the profile.
    return [];
  }
}

function registeredSession(store, id) {
  if (typeof id !== 'string' || !id) return null;
  const session = store?.get?.(id);
  if (!session?.header || session.id !== id ||
      (session.header.id !== undefined && session.header.id !== id)) return null;
  return session;
}

// The registry's path is already canonical. Retain missing paths for inline
// diagnostics; resolving them here could silently change a binding after a
// directory was replaced. Space planning/preflight validates the filesystem.
export function discoverWorkspaces(ctx, { sessionId, workspaceId } = {}) {
  const store = ctx.sessions;
  const session = registeredSession(store, sessionId);
  let sessionHeader = session?.header ?? null;
  const byPath = new Map();
  function add(input, id = null, title) {
    const path = directory(input);
    if (!path) return null;
    const key = pathKey(path);
    if (!byPath.has(key)) {
      const name = (typeof title === 'string' && title.trim()) || basename(path) || path;
      byPath.set(key, { workspaceId: id, path, name });
    }
    return byPath.get(key);
  }

  for (const row of hostRows(ctx)) {
    if (typeof row?.id !== 'string' || !row.id) continue;
    const entry = add(row.path, row.id, row.title);
    if (!entry || sessionHeader || !sessionId || !row.sessionIds?.includes(sessionId)) continue;
    // A restored session may not be live yet. Read only indexed host
    // headers, never synthesize a Session or call a tool on its behalf.
    const header = row.getSessionHeaders?.().find(item => item.id === sessionId);
    const path = directory(header?.cwd);
    if (path && pathKey(path) === pathKey(entry.path)) sessionHeader = header;
  }
  const sessions = store?.list?.() ?? store?.values?.() ?? [];
  for (const item of sessions) {
    if (item && item === registeredSession(store, item.id)) add(item.header.cwd);
  }
  const current = add(sessionHeader?.cwd);
  const workspaces = [...byPath.values()];
  const currentWorkspace = sessionId != null
    ? current
    : workspaces.find(row => row.workspaceId && row.workspaceId === workspaceId) ?? null;
  return { workspaces, currentWorkspace, session, sessionHeader };
}
