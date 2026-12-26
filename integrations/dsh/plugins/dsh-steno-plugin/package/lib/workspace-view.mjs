import { basename, isAbsolute } from 'node:path';
import { normalizeWorkspaceDir } from './space-plan.mjs';
import { discoverWorkspaces } from './workspace-host.mjs';
import { directoryKey, preferenceFor } from './workspace-state.mjs';

export const failure = (code, message, field) => ({ ok: false, error: { code, message, field } });

export function publicStatus(space) {
  let offline = Boolean(space.fault || space.unreachable);
  try { space.backend?.assertRunning(); } catch { offline = true; }
  const spaceStatus = space.invalidConfig ? 'invalid_config' : space.starting ? 'starting' :
    offline ? 'offline' : space.paused ? 'paused' : 'ready';
  const writer = space.writer?.status();
  const autoMemoryEnabled = writer?.autoMemoryEnabled ?? Boolean(space.autoMemoryEnabled);
  return {
    id: space.id, name: space.name, spaceStatus, autoMemoryEnabled,
    autoMemoryState: writer?.autoMemoryState ?? (autoMemoryEnabled ? 'delivery_failed' : 'disabled'),
    pendingCount: writer?.pendingCount ?? 0,
    quarantinedCount: writer?.quarantinedTurns ?? 0,
    lastError: space.validationError?.message ?? writer?.lastError ?? (offline ? '记忆库暂时不可用。' : null),
    dreamEnabled: space.managed ? Boolean(space.backend?.dreamEnabled) : Boolean(space.autoDreamEnabled),
    validationError: space.validationError ?? null,
  };
}

function validatePath(directory, homeDir) {
  if (typeof directory !== 'string' || !directory.trim() || !isAbsolute(directory.trim())) {
    return failure('INVALID_WORKSPACE', '请选择工作区的绝对目录。', 'directory');
  }
  try {
    const real = normalizeWorkspaceDir(directory, homeDir);
    return { ok: true, directory: real, key: directoryKey(real) };
  } catch (error) {
    const detail = error.code === 'ENOENT' ? '工作区目录不存在。' :
      error.code === 'EACCES' || error.code === 'EPERM' ? '无法访问工作区目录。' :
        '请选择有效的真实目录，不能使用文件、重定向或上级路径。';
    return failure('INVALID_WORKSPACE', detail, 'directory');
  }
}

// A missing host entry is not a deletion request. Retain configured roots,
// including disabled ones and rejected rows (for inline validation).
export function workspaceCatalog(ctx, spaces, preferences, homeDir, selection) {
  const host = discoverWorkspaces(ctx, selection);
  const rows = new Map();
  const add = (directory, name, workspaceId = null) => {
    const key = directoryKey(directory);
    if (!rows.has(key)) rows.set(key, {
      key, directory, workspaceId, name: name || basename(directory) || directory,
      independentEnabled: false, spaceId: spaces.has('default') ? 'default' : null,
      independentSpaceId: null, validationError: null, switchError: null,
    });
    return rows.get(key);
  };
  for (const row of host.workspaces) add(row.path, row.name, row.workspaceId);
  for (const space of spaces.values()) {
    for (const root of space.workspaceDirs) {
      const row = add(root, space.id === 'default' ? null : space.name);
      if (row.bound) continue; // a rejected duplicate cannot hide a valid owner
      row.bound = true;
      row.validationError = space.validationError ?? null;
      if (space.id === 'default') continue;
      const record = preferenceFor(preferences, root, space.id);
      if (space.workspaceDirs.length > 1 && !space.invalidConfig) {
        // A legacy multi-root queue has no per-directory ownership marker.
        // Pausing it for one root would also suspend unrelated workspaces.
        row.switchError = failure('SHARED_BINDING', '旧配置将多个目录绑定到同一个库，不能单独切换。', 'directory').error;
      }
      row.independentSpaceId = space.id;
      row.independentEnabled = record?.enabled !== false;
      if (row.independentEnabled || space.invalidConfig) row.spaceId = space.id;
      if (record?.generated && !space.invalidConfig) space.name = row.name;
    }
  }
  for (const row of rows.values()) {
    delete row.bound;
    if (!spaces.has('default')) {
      row.switchError = failure('NO_DEFAULT', '外接配置没有默认库，请先配置默认库。', 'directory').error;
    }
    const check = validatePath(row.directory, homeDir);
    if (!check.ok) row.validationError ??= check.error;
  }
  return { ...host, rows, currentWorkspaceKey: host.currentWorkspace ? directoryKey(host.currentWorkspace.path) : null };
}

export function validateSelection(input, homeDir, rows) {
  const check = validatePath(input?.directory, homeDir);
  if (!check.ok) return check;
  const row = rows.get(check.key);
  if (!row) return failure('UNKNOWN_WORKSPACE', '工作区尚未在宿主登记。请刷新列表。', 'directory');
  if (row.validationError) return { ok: false, error: row.validationError };
  if (row.switchError) return { ok: false, error: row.switchError };
  if (input.spaceId !== undefined && row.independentSpaceId && input.spaceId !== row.independentSpaceId) {
    return failure('DUPLICATE_WORKSPACE', '该目录已有独立记忆库。', 'directory');
  }
  return { ...check, independentSpaceId: row.independentSpaceId, independentEnabled: row.independentEnabled };
}
