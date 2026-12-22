// Optional DSH 0.2.2-rc.5 decoder. Invoked by the archive viewer only, after backup.
// Load hashed local modules, never a profile, service, model or tool. No DSH code bundled.
import assert from "node:assert/strict";
import { openSync, closeSync, readSync, readFileSync } from "node:fs";
import { zstdDecompressSync } from "node:zlib";
import { createHash } from "node:crypto";
import { registerHooks } from "node:module";

const pins = {
  brand: "14feb59256b891982b2017d73ed03ee65e2a7365f48e4902a856acb0e52d5eb0",
  "util-values":
    "8b4ffdf40126d48bd22017b4671f7e90612d01833fc865f7a0b60d3de4183e8b",
  session: "d9911b5e1585bcb142d03ce46eb2990b3fc7c254de5a76d3ffb124bd2469216c",
  "session-format":
    "6c7417ec2cd555e2781197d91c4566c88ffcf2728f362d7a2937859be57226ec",
  "session-format-catalog":
    "836bbb772ab505c299f1a4a246164c50c7c08b67ab0d17f1251d7ea2cd8c1818",
  "session-format-v0-to-v1":
    "130bd453ae418537f423ecc9419d1184ac9d66d501101eedbc7f721b0bdabd91",
  "session-format-v1-to-v2":
    "b2b401d880bb000017ba8663c4448b501427b23a1cd2f9fdb04cb7ec9d763eff",
  "session-format-v2-to-v3":
    "0dc56fb447e9046fc25995bcd08dbac26e832eba6e9eb583ef49d26467c27cd7",
  "session-format-v3-to-v4":
    "da0b0c2e1460316e659f48f4222730962046b3634d1fb634683bb7243a7bba80",
  "compaction-image-offload/projection":
    "205b873f17bd73e96f474e9f2bae3dd92375b6e29d706f34bee24e869507e113",
  "compaction-image-offload/project-message":
    "8f8341afd28e967df5aa57f5f4d3d7c9a386fee39c91f4899f779c470ae3198b",
  "session-persistence-jsonl":
    "69efef5f84dddf947032bc1425067878fa610416c8885acde2ded9b01230c9b7",
};
const modules = new Map();
const ns = "@deepseek-ai/dsh-";
const fd = openSync(process.argv[2], "r");
function bytes(pos, size) {
  assert(Number.isSafeInteger(size) && size > 0 && size < 32 * 1024 * 1024);
  const b = Buffer.alloc(size);
  assert.equal(readSync(fd, b, 0, size, pos), size);
  return b;
}
try {
  const hdr = bytes(0, 16);
  const base = 8 + hdr.readUInt32LE(4);
  const index = JSON.parse(bytes(16, hdr.readUInt32LE(12)));
  const packages =
    index.files.dsh.files.node_modules.files["@deepseek-ai"].files;
  for (const [name, hash] of Object.entries(pins)) {
    const [pkg, part] = name.split("/");
    const lib = packages["dsh-" + pkg].files.lib.files;
    const file = part ? lib.types.files[part + ".js"] : lib["index.js"];
    const b = bytes(base + Number(file.offset), file.size);
    assert.equal(
      createHash("sha256").update(b).digest("hex"),
      hash,
      "version drift: " + name,
    );
    const s = b.toString("utf8");
    if (name === "session-persistence-jsonl") {
      // Private pure helpers only. Never evaluate the persistence service itself.
      const rows = s.split(/\r?\n/);
      const block = (first, last) => rows.slice(first - 1, last).join("\n");
      modules.set(
        "frames",
        [
          block(858, 870),
          block(880, 899),
          block(1293, 1293),
          block(1305, 1368),
          block(2298, 2300),
          "export { encodeSegment, projectKey, scanZstdFrames, assertZstdHeaderFrame };",
        ].join("\n"),
      );
    } else modules.set(ns + name, s);
  }
} finally {
  closeSync(fd);
}

// Non-format dependencies fail closed: never boot services or generate messages.
const stop =
  'function deny(){ throw Error("outside read-only V4 format scope"); } ';
modules.set(
  "@deepseek-ai/cordis",
  stop + "export class Service {constructor(){deny()}}",
);
modules.set(
  ns + "scope",
  stop + "export {deny as scopeOf,deny as scopeTarget}",
);
modules.set(
  ns + "llm",
  stop + "export {deny as callConfigEquals,deny as AssistantStreamAccumulator}",
);
modules.set(ns + "util-time", stop + "export {deny as fourDigitYearEpoch}");
const hooks = registerHooks({
  resolve(id, ctx, next) {
    if (id === "./project-message.js")
      id = ns + "compaction-image-offload/project-message";
    if (modules.has(id)) return { url: "w11:" + id, shortCircuit: true };
    if (["node:path", "node:crypto", "node:util"].includes(id))
      return next(id, ctx);
    throw Error("unlisted import: " + id);
  },
  load(url, ctx, next) {
    if (!url.startsWith("w11:")) return next(url, ctx);
    return {
      format: "module",
      source: modules.get(url.slice(4)),
      shortCircuit: true,
    };
  },
});
export const { sessionFormatCatalog: catalog } = await import(
  ns + "session-format-catalog"
);
export const { sessionFormatLogFilename } = await import(ns + "session-format");
export const {
  encodeSegment,
  projectKey,
  scanZstdFrames,
  assertZstdHeaderFrame,
} = await import("frames");
export const { Session } = await import(ns + "session");
export const { imageOffloadProjection } = await import(
  ns + "compaction-image-offload/projection"
);
hooks.deregister();
assert.equal(catalog.currentVersion, 4);

// Decode from an authorized in-memory copy only. On any incompatibility the
// caller refuses search. Falling back to scanning obsolete event text is unsafe.
const data = readFileSync(0);
const { frames, tornStart } = scanZstdFrames(data);
assert.equal(tornStart, undefined);
assert(frames.length > 0);
const utf8 = new TextDecoder("utf-8", { fatal: true });
let remaining = 128 * 1024 * 1024;
let decoder;
for (const { start, end } of frames) {
  assert(remaining > 0);
  const block = zstdDecompressSync(data.subarray(start, end), {
    maxOutputLength: remaining,
  });
  remaining -= block.length;
  if (start === 0) assertZstdHeaderFrame(block);
  const lines = utf8.decode(block).split("\n");
  assert.equal(lines.pop(), "");
  for (const line of lines) {
    const row = JSON.parse(line);
    if (!decoder) {
      assert.equal(row.version, 4);
      decoder = catalog.createRestore(row, {
        recovery: "strict",
        validation: "current",
      });
    } else decoder.decodeRow(row);
  }
}
const { header, events, inheritedEventCount } = decoder.finish();
const session = Session.fromRestore(
  header.id,
  events,
  header,
  inheritedEventCount,
  "detached",
  [imageOffloadProjection],
);
const visible = session.deriveMessages();
const turns = [];
for (const message of visible) {
  // Keep each block separate. Never invent an adjacent phrase across an image/tool call.
  for (const [ordinal, block] of message.content.entries()) {
    if (block.type !== "text") continue;
    assert(typeof block.text === "string" && typeof message.id === "string");
    const id = Buffer.from(JSON.stringify([message.id, ordinal])).toString(
      "base64url",
    );
    turns.push({ id, role: message.role, text: block.text });
  }
}
process.stdout.write(
  JSON.stringify({ turns, events: events.length, visible: visible.length }),
);
