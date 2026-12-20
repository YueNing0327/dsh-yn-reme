// Live check against the local ReMe service on 3457 (read-only).
// Usage: node test/live-search.mjs [query]
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { homedir } from "node:os";
import assert from "node:assert/strict";

const endpoint = process.env.REME_ENDPOINT || "http://127.0.0.1:3457";
const query = process.argv[2] || "DSH";
const token = process.env.REME_TOKEN
  || readFileSync(join(homedir(), ".dsh/reme-desktop/control/instance-token"), "utf8").trim();

const headers = { "Content-Type": "application/json", "X-ReMe-API-Token": token };

async function post(job, payload) {
  const response = await fetch(endpoint + "/" + job, { method: "POST", headers, body: JSON.stringify(payload) });
  const body = await response.json().catch(() => ({}));
  return { status: response.status, body };
}

const health = await post("health_check", {});
assert.equal(health.status, 200, "health_check HTTP status");
assert.ok(health.body.metadata && health.body.metadata.health, "health metadata present");

const list = await post("list", {
  path: "",
  recursive: true,
  sort_by: "mtime",
  extensions: ["md", "markdown", "txt", "yaml", "yml"],
  limit: 20,
});
assert.equal(list.status, 200, "list HTTP status");
const items = list.body.metadata && list.body.metadata.items;
assert.ok(Array.isArray(items), "list returns items array");

const search = await post("search", { query, limit: 3 });
assert.equal(search.status, 200, "search HTTP status");
assert.ok(search.body.success !== false, "search succeeded");

console.log(JSON.stringify({
  health: { status: health.status, healthy: health.body.metadata.health.healthy, version: health.body.metadata.health.version },
  list: { status: list.status, count: items.length, sample: items.slice(0, 3) },
  search: { status: search.status, answerChars: String(search.body.answer ?? "").length, answerHead: String(search.body.answer ?? "").slice(0, 160) },
}, null, 2));
