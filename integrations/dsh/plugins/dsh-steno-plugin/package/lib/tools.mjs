import core from './core.mjs';

export const TOOL_STENO_SEARCH = 'steno_search';
export const TOOL_STENO_FIND = 'steno_find';
export const TOOL_STENO_LIST = 'steno_list';
export const TOOL_STENO_LOAD = 'steno_load';
export const TOOL_STENO_WRITE = 'steno_write';
export const TOOL_STENO_HOT = 'steno_hot';

export function legacyMode(options, env) {
  return options.enableLegacyRemeAlias ?? /^(1|true|yes)$/i.test(env.STENO_ENABLE_LEGACY_REME_ALIAS?.trim());
}

export function toolDefinitions(config, legacy, sharedReads) {
  return core.getToolDefinitions({
    legacy, sharedReads, enableWriteTools: config.enableWriteTools, enableHotTool: config.enableHotTool,
    customQueryGuide: config.customQueryGuide,
  });
}

// defineTool consumes a per-field spec, not an arbitrary MCP JSON Schema.
// Its native subset excludes ranges, lengths and root oneOf. The common
// executor enforces the entire contract, including the two write forms.
function hostProperties({ properties, required = [] }) {
  return Object.fromEntries(Object.entries(properties).map(([name, schema]) => [
    name, { ...hostField(schema), ...(required.includes(name) ? { required: true } : {}) },
  ]));
}

function hostField(schema) {
  const result = { type: schema.type };
  if (schema.description) result.description = schema.description;
  if (schema.enum) result.enum = schema.enum;
  if (schema.items) result.items = hostField(schema.items);
  if (schema.properties) result.properties = hostProperties(schema);
  if (schema.type === 'object') result.additionalProperties = schema.additionalProperties;
  return result;
}

function present(name, args) {
  const action = name.slice(name.indexOf('_') + 1);
  const write = action === 'write';
  return {
    card: 'generic', kind: write ? 'edit' : 'read',
    title: write ? 'Steno write (create-only)' : ('Steno ' + action + ': ' + (args?.query ?? args?.keyword ?? args?.path ?? '')),
    rawInput: write ? {} : args,
  };
}

function exposeSchema(definition, registry) {
  // DSH compiles the parameter root as open. Close it before registration.
  // Publish readSpace only when an operator has granted a directional read;
  // the session's own grant is checked independently on every execution.
  const schema = definition.parameters;
  if (schema.type === 'object') schema.additionalProperties = false;
  if (!registry || !(schema.properties ?? schema).readSpace) return definition;
  const ordinary = structuredClone(schema);
  delete (ordinary.properties ?? ordinary).readSpace;
  return {
    ...definition,
    get parameters() {
      return registry.list().some(space => space.sharedReadSpaces?.length) ? schema : ordinary;
    },
  };
}

export function registerStenoTools(ctx, {
  client, configSource, registry, legacy = false, defineTool = definition => definition,
  definitions = toolDefinitions(typeof configSource === 'function' ? configSource() : configSource, legacy, Boolean(registry)),
}) {
  const getConfig = typeof configSource === 'function' ? configSource : () => configSource;
  const disposers = [];
  const dispose = () => {
    for (const release of disposers.splice(0).reverse()) {
      try { release(); } catch { /* Continue releasing the remaining host registrations. */ }
    }
  };

  async function execute(name, args, exec) {
    try {
      const { signal } = exec;
      const session = exec.agent?.session;
      if (!registry) {
        const config = getConfig();
        if (config.rootAgentsOnly && (session?.header?.origin === 'subagent' || session?.header?.delegationDepth > 0)) {
          throw new Error('rootAgentsOnly is enabled');
        }
        return core.executeTool(name, args, { config, client, signal, legacy });
      }

      const owner = registry.route(session);
      if (!args || typeof args !== 'object' || Array.isArray(args)) throw new TypeError('Invalid tool arguments');
      const { readSpace, ...input } = args;
      const space = await registry.forTool(session, owner, readSpace, name, signal);
      const result = await core.executeTool(name, input, { config: space, client: space.client, signal, legacy });
      if (registry.get(space.id) !== space || registry.route(session) !== owner) throw new Error('Space binding changed');
      return result;
    } catch (error) {
      return core.failureResult(error);
    }
  }

  try {
    for (const { name, description, inputSchema } of definitions) {
      // Newer hosts can register before a native executor exists. Their
      // .get() requires an executor, whereas .registered() is a pure lookup.
      const existing = typeof ctx.tools.registered === 'function'
        ? ctx.tools.registered(name)
        : ctx.tools.has?.(name) || ctx.tools.get?.(name) || ctx.tools.registry?.has?.(name);
      if (existing) {
        throw new Error('Duplicate Steno tool: ' + name + '. Disable the old plugin before loading Steno.');
      }
      const definition = defineTool({
        name, description, parameters: hostProperties(inputSchema),
        async execute(args = {}, exec = {}) {
          const result = await execute(name, args, exec);
          // A returned error string is a successful tool in DSH. Throw instead
          // so ToolRuntime marks the model-facing result as isError.
          if (result.isError) throw new Error(result.value.error);
          return result.text;
        },
        output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
        presentCall: args => present(name, args),
      });
      const release = ctx.tools.register(exposeSchema(definition, registry));
      if (typeof release === 'function') disposers.push(release);
    }
  } catch (error) {
    dispose();
    throw error;
  }
  return dispose;
}
