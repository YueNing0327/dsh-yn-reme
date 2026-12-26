import assert from 'node:assert/strict';
import { PassThrough, Readable } from 'node:stream';
import test from 'node:test';
import { createStdioEndpoint, serveStdio, ToolFailure } from '../stdio.mjs';

const tools = [{ name: 'probe', inputSchema: { type: 'object' } }];
const request = (id, method, params) => JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n';
async function exchange(messages, call) {
  let bytes = '';
  const output = new PassThrough();
  output.setEncoding('utf8').on('data', line => { bytes += line; });
  await serveStdio({ input: Readable.from(messages), output, call, tools });
  return bytes.trimEnd().split('\n').map(line => JSON.parse(line));
}

test('stdio advertises only registered tools; notifications and malformed frames never invoke them', async () => {
  let calls = 0;
  const results = await exchange([
    request(0, 'initialize', { protocolVersion: '2025-06-18' }),
    request(undefined, 'notifications/initialized'),
    request(1, 'tools/list'),
    request(undefined, 'tools/call', { name: 'probe' }),
    request(2, 'tools/call', { name: 'other' }),
    request(3, 'tools/call', { name: 'probe', arguments: null }),
    '{\nnull\n', request('a', 'tools/call', { name: 'probe' }),
  ], async () => { calls++; return { text: '原文\nsource', value: { private: true } }; });
  assert.equal(calls, 1);
  assert.equal(results[0].result.protocolVersion, '2025-06-18');
  assert.deepEqual(results[1].result.tools, tools);
  assert.deepEqual(results.slice(2, 6).map(row => row.error.code), [-32602, -32602, -32700, -32600]);
  assert.deepEqual(results[6], {
    jsonrpc: '2.0', id: 'a', result: { content: [{ type: 'text', text: '原文\nsource' }], isError: false },
  });
});

test('stdio does not reveal internal exceptions', async () => {
  const results = await exchange([1, 2].map(id => request(id, 'tools/call', { name: 'probe', arguments: { id } })),
    async (_, { id }) => { throw id === 1 ? new Error('hidden') : new ToolFailure('visible'); });
  assert.ok(results.every(row => row.result.isError));
  assert.doesNotMatch(JSON.stringify(results), /hidden/);
  assert.equal(results[1].result.content[0].text, 'visible');
});

test('unconfigured stdio cannot execute either core or host calls; aliases replace, never duplicate', async () => {
  for (const legacy of [false, true]) {
    const endpoint = createStdioEndpoint({
      file: '', legacy, extensions: () => ({ tools, call: () => assert.fail('extension reached') }),
    });
    assert.equal(endpoint.tools.length, 7);
    const search = legacy ? 'reme_search' : 'steno_search';
    assert.equal(endpoint.tools[0].name, search);
    await assert.rejects(endpoint.call(search, { query: 'nothing' }), /binding/);
    await assert.rejects(endpoint.call('probe', {}), /binding/);
  }
});
