import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { getToolDefinitions, validateArguments } from './definitions.mjs';
import { openRegistry } from './registry.mjs';

const versions = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const error = (id, code, message) => ({ jsonrpc: '2.0', id, error: { code, message } });

/** Only explicitly public messages may cross the transport. Never echo an exception, request or registry. */
export class ToolFailure extends Error {}

/** Pin a host-supplied connection. Extensions never see arguments until the published schema passes. */
export function createStdioEndpoint({
  file = process.env.STENO_REGISTRY, cwd = process.cwd(),
  legacy = process.env.STENO_ENABLE_LEGACY_REME_ALIAS === '1', extensions,
} = {}) {
  let registry;
  try { registry = openRegistry(file, cwd); }
  catch { /* Keep discovery available, but a broken binding cannot authorize a call. */ }
  const owner = registry?.owner;
  const tools = getToolDefinitions({
    legacy, sharedReads: !!owner?.sharedReadSpaces?.length,
    enableWriteTools: owner?.enableWriteTools, enableHotTool: owner?.enableHotTool,
    customQueryGuide: owner?.customQueryGuide,
  });
  const extra = extensions?.({ file, cwd, legacy, registry });
  if (extra) tools.push(...extra.tools);
  async function call(name, args) {
    if (!registry) throw new ToolFailure('Steno workspace unavailable. Check the binding and reconnect.');
    const extension = extra?.tools.find(tool => tool.name === name);
    if (!extension) return registry.call(name, args, { legacy });
    try { validateArguments(extension, args); }
    catch { throw new ToolFailure('Invalid or unexpected tool argument.'); }
    registry.assertCurrent();
    const value = await extra.call(name, args);
    registry.assertCurrent();
    return { text: JSON.stringify(value), isError: false };
  }
  return { tools, call };
}

export function serveRegistry(options) {
  return serveStdio(createStdioEndpoint(options));
}

/** Newline-delimited JSON-RPC 2.0. Call returns the same {text,isError} the host plugin sees. */
export async function serveStdio({
  tools, call, input = process.stdin, output = process.stdout,
  serverInfo = { name: 'Steno', version: '3.3.0' },
}) {
  const names = new Set(tools.map(tool => tool.name));
  if (names.size !== tools.length) throw new Error('Duplicate MCP tool name');
  async function dispatch(line) {
    let message;
    try { message = JSON.parse(line); }
    catch { return error(null, -32700, 'Parse error'); }
    if (!object(message) || message.jsonrpc !== '2.0' || typeof message.method !== 'string') {
      return error(null, -32600, 'Invalid request');
    }
    const { id, method, params = {} } = message;
    if (id === undefined) return; // Notifications cannot perform tool calls.
    if (typeof id !== 'string' && !Number.isSafeInteger(id)) return error(null, -32600, 'Invalid request id');
    if (!object(params)) return error(id, -32602, 'Invalid params');
    const reply = result => ({ jsonrpc: '2.0', id, result });
    switch (method) {
      case 'initialize':
        return reply({
          protocolVersion: versions.includes(params.protocolVersion) ? params.protocolVersion : versions[0],
          capabilities: { tools: {} }, serverInfo,
        });
      case 'ping': return reply({});
      case 'tools/list': return reply({ tools });
      case 'tools/call': {
        if (!names.has(params.name)) return error(id, -32602, 'Unknown tool');
        const args = params.arguments === undefined ? {} : params.arguments;
        if (!object(args)) return error(id, -32602, 'Invalid tool arguments');
        const render = (text, isError) => reply({ content: [{ type: 'text', text }], isError });
        try {
          const result = await call(params.name, args);
          if (typeof result.text !== 'string') throw new Error('Invalid tool response');
          return render(result.text, !!result.isError);
        } catch (cause) {
          return render(cause instanceof ToolFailure ? cause.message : 'Steno request failed. Check workspace binding and service.', true);
        }
      }
      default: return error(id, -32601, 'Method not found');
    }
  }

  // Serialize mutations on a connection. Cross-process locks remain the responsibility of the tools.
  for await (const line of createInterface({ input, crlfDelay: Infinity })) {
    const response = await dispatch(line);
    if (response && !output.write(JSON.stringify(response) + '\n')) await once(output, 'drain');
  }
}
