import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { failure } from './workspace-view.mjs';

async function protocol() {
  try { return await import('@deepseek-ai/dsh-typert-protocol'); }
  catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND' || !process.resourcesPath) throw error;
    return import(pathToFileURL(join(process.resourcesPath,
      'app.asar/dsh/node_modules/@deepseek-ai/dsh-typert-protocol/lib/index.js')).href);
  }
}

// Deliberately separate from the read-only remePanel grant and the tool set.
// SRC Typert uses the actual parameter identifier as the wire field name.
export async function mountWorkspaceGateway(ctx, registry) {
  const { TypertRemoteService, Remote } = await protocol();
  const initializers = [];
  async function invoke(context, method, input) {
    if (context.invocation && context.invocation.peer?.principal?.kind !== 'owner') {
      return failure('FORBIDDEN', '仅宿主所有者可管理工作区记忆。', 'permission');
    }
    if (!input || typeof input !== 'object' || Array.isArray(input)) {
      return failure('INVALID_REQUEST', '请提供工作区参数。', 'input');
    }
    try { return await registry[method](input); }
    catch { return failure('UNAVAILABLE', '记忆服务不可用，请刷新后重试。', 'settings'); }
  }

  class WorkspaceGateway extends TypertRemoteService {
    constructor(context) {
      super(context, 'stenoWorkspaces');
      for (const initialize of initializers) initialize.call(this);
    }

    overview(input) { return invoke(this.ctx, 'overview', input); }
    activeSession(input) { return invoke(this.ctx, 'activeSession', input); }
    validateWorkspace(input) { return invoke(this.ctx, 'validateWorkspace', input); }
    setIndependent(input) { return invoke(this.ctx, 'setIndependent', input); }
    setAutoMemory(input) { return invoke(this.ctx, 'setAutoMemory', input); }
  }

  for (const method of ['overview', 'activeSession', 'validateWorkspace', 'setIndependent', 'setAutoMemory']) {
    Remote(method)(WorkspaceGateway.prototype[method], {
      kind: 'method', name: method, static: false, private: false,
      addInitializer: initialize => initializers.push(initialize),
    });
  }
  await ctx.plugin(WorkspaceGateway);
}
