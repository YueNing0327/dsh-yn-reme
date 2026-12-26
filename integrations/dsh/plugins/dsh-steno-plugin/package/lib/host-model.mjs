import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const provider = 'deepseek-account';
// Only Python auto_memory and auto_tag jobs advertise these tools. The DSH
// tool runtime is never invoked and no tool is resolved by a renderer name.
const memoryTools = new Set([
  'daily_write', 'read', 'edit', 'write', 'frontmatter_update', 'frontmatter_read', 'list_tags',
]);

async function hostProtocol() {
  // Keep the optional peer out of the cold path on older/standalone hosts.
  if (process.resourcesPath) {
    const entry = join(process.resourcesPath, 'app.asar/dsh/node_modules/@deepseek-ai/dsh-llm/lib/index.js');
    return import(pathToFileURL(entry).href);
  }
  return import('@deepseek-ai/dsh-llm');
}

function required(value) {
  if (!value) throw new Error('Invalid Steno model exchange');
}

function textBlocks(content) {
  if (typeof content === 'string') return [{ type: 'text', text: content }];
  required(Array.isArray(content));
  return content.map(part => {
    required(part?.type === 'text' && typeof part.text === 'string');
    return { type: 'text', text: part.text };
  });
}

function toolCall(id, name, args, names) {
  required(typeof id === 'string' && id && names.has(name) && typeof args === 'string');
  const parsed = JSON.parse(args);
  required(parsed && typeof parsed === 'object' && !Array.isArray(parsed));
  return { type: 'tool-call', id, name, arguments: args };
}

function request(body, model, protocol) {
  required(!body.stream && Array.isArray(body.messages) && body.messages.length);
  const tools = (body.tools ?? []).map(tool => {
    const fn = tool.function;
    required(tool.type === 'function' && memoryTools.has(fn?.name) && fn.parameters?.type === 'object');
    return { name: fn.name, description: fn.description || '', parameters: fn.parameters };
  });
  const names = new Set(tools.map(tool => tool.name));
  const messages = body.messages.map(message => {
    const content = textBlocks(message.content ?? '');
    switch (message.role) {
      case 'system':
        return protocol.createSystemMessage(content.map(part => part.text).join('\n'));
      case 'user':
        return protocol.createUserMessage({ source: { kind: 'steno-auto-memory' }, content });
      case 'assistant':
        for (const call of message.tool_calls ?? []) {
          required(call.type === 'function');
          content.push(toolCall(call.id, call.function.name, call.function.arguments, names));
        }
        return protocol.createAssistantMessage({ source: { provider, model }, content });
      case 'tool':
        required(typeof message.tool_call_id === 'string' && message.tool_call_id);
        return protocol.createToolResultMessage({ callId: message.tool_call_id, content, isError: false });
      default: throw new Error('Unsupported Steno model role');
    }
  });
  return { messages, tools, names };
}

function completion(assembler, names, alias) {
  const calls = [];
  let content = '';
  for (const block of assembler.blocks()) {
    if (block.type === 'text') content += block.text;
    else if (block.type === 'tool-call') {
      const call = toolCall(block.id, block.name, block.arguments, names);
      calls.push({ id: call.id, type: 'function', function: { name: call.name, arguments: call.arguments } });
    }
    // No thinking, replay metadata, or provider error text crosses the bridge.
  }
  required(calls.length ? assembler.finish.kind === 'tool-calls' : assembler.finish.kind === 'stop' && content.trim());
  const message = { role: 'assistant', content: content || null };
  if (calls.length) message.tool_calls = calls;
  const usage = assembler.usage ?? {};
  const prompt = (usage.inputTokens ?? 0) + (usage.cacheReadTokens ?? 0) + (usage.cacheWriteTokens ?? 0);
  const output = usage.outputTokens ?? 0;
  return {
    id: 'chatcmpl-' + randomUUID(), object: 'chat.completion',
    created: Math.floor(Date.now() / 1000), model: alias,
    choices: [{ index: 0, message, finish_reason: calls.length ? 'tool_calls' : 'stop' }],
    usage: { prompt_tokens: prompt, completion_tokens: output, total_tokens: prompt + output },
  };
}

// Caller supplies an account-bound signal and the exact model captured on the
// original turn. Never treat a worker's model alias or options as a host route.
export async function callHostModel({ llm, model, body, signal }) {
  signal.throwIfAborted();
  try {
    required(typeof model === 'string' && model.trim());
    const protocol = await hostProtocol();
    const { messages, tools, names } = request(body, model, protocol);
    signal.throwIfAborted();
    const call = await llm.prepareCall({ provider, model }, signal, (controls, info) => {
      const effort = info.reasoning?.efforts?.[0]?.id;
      return effort === undefined ? controls : { ...controls, reasoningEffort: effort };
    });
    signal.throwIfAborted();
    required(call.config.provider === provider && call.config.model === model);
    // Do not pass sessionId: DSH can otherwise attach actual session logs,
    // which are outside the minimal auto-memory messages in this request.
    const options = Object.freeze({ ...call.config, messages, tools, purpose: 'steno-auto-memory', signal });
    const assembler = new protocol.BlockAssembler();
    let finished = false;
    for await (const chunk of call.stream(options)) {
      signal.throwIfAborted();
      required(!finished);
      if (chunk.type === 'finish') finished = true;
      assembler.push(chunk);
    }
    signal.throwIfAborted();
    required(finished);
    return completion(assembler, names, body.model);
  } catch {
    signal.throwIfAborted();
    throw new Error('Steno host model unavailable or returned an invalid response');
  }
}
