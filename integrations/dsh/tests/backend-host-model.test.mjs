import test from "node:test";
import assert from "node:assert/strict";
import { callHostModel } from "../plugins/dsh-steno-plugin/package/lib/host-model.mjs";

function exchange(stream) {
  const controller = new AbortController();
  const calls = [];
  const prepared = [];
  const input = {
    llm: {
      async prepareCall(config, signal, select) {
        prepared.push({ config, signal });
        return {
          config: {
            ...config,
            ...select({}, { reasoning: { efforts: [{ id: "off" }] } }),
          },
          stream(options) {
            calls.push(options);
            return stream(options);
          },
        };
      },
    },
    sessionId: "original-chat",
    model: "same-account-model",
    body: {
      model: "worker-alias",
      provider: "ignored",
      sessionId: "also-ignored",
      headers: { Authorization: "ignored" },
      tools: [
        {
          type: "function",
          function: {
            name: "daily_write",
            description: "Save",
            parameters: { type: "object" },
          },
        },
      ],
      messages: [
        { role: "system", content: "Memory service" },
        { role: "user", content: [{ type: "text", text: "Input" }] },
      ],
    },
    signal: controller.signal,
  };
  return { controller, calls, prepared, input };
}

test("host protocol converts auto-memory tools without forwarding route overrides or session logs", async () => {
  const { input, prepared, calls } = exchange(async function* (options) {
    if (options.messages.at(-1).role === "tool") {
      yield { type: "text-delta", index: 0, text: "Done." };
      yield { type: "finish", reason: { kind: "stop" } };
      return;
    }
    yield { type: "reasoning-delta", index: 0, text: "private-reasoning" };
    yield {
      type: "tool-call-delta",
      index: 1,
      id: "c",
      name: "daily_write",
      argumentsDelta: '{"name":',
    };
    yield {
      type: "tool-call-delta",
      index: 1,
      id: "c",
      argumentsDelta: '"note"}',
    };
    yield {
      type: "usage",
      usage: { inputTokens: 10, cacheReadTokens: 5, outputTokens: 3 },
    };
    yield { type: "finish", reason: { kind: "tool-calls" } };
  });
  const response = await callHostModel(input);
  assert.deepEqual(prepared[0].config, {
    provider: "deepseek-account",
    model: input.model,
  });
  assert.equal(prepared[0].signal, input.signal);
  assert.equal(calls[0].signal, input.signal);
  assert.equal(calls[0].provider, "deepseek-account");
  assert.equal(calls[0].model, input.model);
  assert.equal(calls[0].reasoningEffort, "off");
  assert.equal(calls[0].sessionId, undefined);
  assert.equal(calls[0].headers, undefined);
  assert.equal(calls[0].tools[0].name, "daily_write");
  assert.equal(response.model, "worker-alias");
  assert.equal(response.choices[0].finish_reason, "tool_calls");
  assert.equal(response.usage.total_tokens, 18);
  assert(!JSON.stringify(response).includes("private-reasoning"));
  const message = response.choices[0].message;
  assert.equal(message.tool_calls[0].function.arguments, '{"name":"note"}');
  input.body.messages.push(message, {
    role: "tool",
    tool_call_id: "c",
    content: "ok",
  });
  const next = await callHostModel(input);
  assert.equal(calls[1].messages.at(-1).toolCallId, "c");
  assert.equal(calls[1].messages.at(-2).content.at(-1).name, "daily_write");
  assert.equal(next.choices[0].message.content, "Done.");
});

test("fails closed on a changed route, cancellation, or incomplete or malformed output", async () => {
  const { input, calls, controller } = exchange(() => []);
  const route = input.llm.prepareCall;
  input.llm.prepareCall = (...args) =>
    route({ provider: "other", model: input.model }, ...args.slice(1));
  await assert.rejects(callHostModel(input), /unavailable/);
  assert.equal(calls.length, 0);
  input.llm.prepareCall = async (...args) => {
    const value = await route(...args);
    controller.abort();
    return value;
  };
  await assert.rejects(callHostModel(input), { name: "AbortError" });
  assert.equal(calls.length, 0);

  for (const stream of [
    [{ type: "text-delta", index: 0, text: "partial" }],
    [{ type: "finish", reason: { kind: "error", message: "secret" } }],
    [
      {
        type: "tool-call-delta",
        index: 0,
        name: "unlisted",
        id: "c",
        argumentsDelta: "{}",
      },
      { type: "finish", reason: { kind: "tool-calls" } },
    ],
    [
      {
        type: "tool-call-delta",
        index: 0,
        name: "daily_write",
        id: "c",
        argumentsDelta: "private",
      },
      { type: "finish", reason: { kind: "tool-calls" } },
    ],
  ]) {
    const fixture = exchange(() => stream);
    await assert.rejects(
      callHostModel(fixture.input),
      /unavailable or returned an invalid response$/,
    );
  }
});

test("rejects media, unapproved tools and worker streaming before model preparation", async () => {
  for (const mutate of [
    (body) => {
      body.stream = true;
    },
    (body) => {
      body.messages[1].content = [
        { type: "image_url", image_url: { url: "example" } },
      ];
    },
    (body) => {
      body.tools[0].function.name = "run_shell";
    },
  ]) {
    const { input, prepared } = exchange(() => []);
    mutate(input.body);
    await assert.rejects(callHostModel(input), /unavailable/);
    assert.equal(prepared.length, 0);
  }
});
