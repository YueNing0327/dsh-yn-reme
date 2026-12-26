// Only the two model providers are deterministic fixtures. ReMe, AgentScope,
// file tools, vector/keyword indexes and all HTTP requests are real.
import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { createServer } from "node:http";
import { once } from "node:events";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

function embed(text, dimensions) {
  const vector = Array(dimensions).fill(0);
  const terms = text.toLowerCase().match(/[a-z0-9]+|[\p{Script=Han}]/gu) || [
    text,
  ];
  for (const term of terms) {
    vector[
      createHash("sha256").update(term).digest().readUInt32LE() % dimensions
    ]++;
  }
  const norm = Math.hypot(...vector);
  return vector.map((value) => value / norm);
}

// Request a normal daily_write tool call. The fixture never accesses the
// backend's workspace or modifies a file; the real auto_memory job does both.
function completion({ messages, tools = [], model, stream }) {
  assert(!stream, "Set STENO_LLM_STREAM=0 for the local test provider");
  const text = JSON.stringify(messages);
  const marker = text.match(/STENOAUTO[a-zA-Z0-9]+/)?.[0];
  const call = tools.find((tool) => tool.function.name === "daily_write");
  const message = { role: "assistant", content: "Done." };
  if (call && !messages.some((item) => item.role === "tool")) {
    const sessionId = text.match(/session_id=([a-zA-Z0-9_-]+)/)?.[1];
    const date = text.match(/\bdate=(\d{4}-\d{2}-\d{2})/)?.[1];
    assert(marker && sessionId && date, "Expected a dated synthetic turn");
    const args = {
      name: marker,
      description: "Isolated daily memory " + marker,
      content: "Captured " + marker,
      date,
      session_id: sessionId,
      metadata: { memory_tags: ["isolation"] },
    };
    message.content = null;
    message.tool_calls = [
      {
        id: "call_" + randomUUID(),
        type: "function",
        function: { name: "daily_write", arguments: JSON.stringify(args) },
      },
    ];
  }
  return {
    id: "chatcmpl-" + randomUUID(),
    object: "chat.completion",
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [
      {
        index: 0,
        message,
        finish_reason: message.tool_calls ? "tool_calls" : "stop",
      },
    ],
    usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
  };
}

export async function localModels() {
  const stats = { embeddings: 0, completions: 0, dailyTools: 0, errors: [] };
  const server = createServer(async (req, res) => {
    res.setHeader("Content-Type", "application/json");
    try {
      assert.equal(req.method, "POST");
      let raw = "";
      for await (const chunk of req.setEncoding("utf8")) raw += chunk;
      const body = JSON.parse(raw);
      let response;
      if (req.url === "/v1/embeddings") {
        const inputs = Array.isArray(body.input) ? body.input : [body.input];
        stats.embeddings += inputs.length;
        response = {
          object: "list",
          model: body.model,
          data: inputs.map((s, index) => ({
            object: "embedding",
            index,
            embedding: embed(s, body.dimensions || 1024),
          })),
          usage: { prompt_tokens: inputs.length, total_tokens: inputs.length },
        };
      } else {
        assert.equal(req.url, "/v1/chat/completions");
        response = completion(body);
        stats.completions++;
        if (response.choices[0].message.tool_calls) stats.dailyTools++;
      }
      res.end(JSON.stringify(response));
    } catch (error) {
      stats.errors.push(error.message);
      res.statusCode = 400;
      res.end(JSON.stringify({ error: { message: error.message } }));
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {
    base: "http://127.0.0.1:" + server.address().port + "/v1",
    stats,
    close: () =>
      new Promise((resolve) => {
        server.close(resolve);
        server.closeAllConnections();
      }),
  };
}

export function isolatedEnvironment(root, python, base) {
  // Allowlist instead of copying the desktop's credentials, plugin paths or
  // overrides. Home and temp files are private to this test run.
  const home = join(root, "home");
  const temp = join(root, "tmp");
  for (const dir of [home, temp]) mkdirSync(dir, { recursive: true });
  const inherited = Object.fromEntries(
    Object.entries(process.env).filter(([name]) =>
      /^(PATH|SystemRoot|windir|ComSpec|PATHEXT|LANG|LC_ALL|TIKTOKEN_CACHE_DIR)$/i.test(
        name,
      ),
    ),
  );
  return {
    ...inherited,
    HOME: home,
    USERPROFILE: home,
    TEMP: temp,
    TMP: temp,
    TMPDIR: temp,
    LOCALAPPDATA: home,
    APPDATA: home,
    HF_HUB_OFFLINE: "1",
    NO_PROXY: "localhost,127.0.0.1,::1",
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONUTF8: "1",
    STENO_WORKSPACE_DIR: join(root, "steno"),
    STENO_PYTHON: python,
    STENO_LLM_STREAM: "0",
    EMBEDDING_BACKEND: "openai",
    EMBEDDING_BASE_URL: base,
    EMBEDDING_API_KEY: "local-test",
    EMBEDDING_MODEL_NAME: "local-1024",
    LLM_BACKEND: "openai",
    LLM_BASE_URL: base,
    LLM_API_KEY: "local-test",
    LLM_MODEL_NAME: "local-daily",
    OPENAI_BASE_URL: base,
    OPENAI_API_KEY: "local-test",
  };
}
