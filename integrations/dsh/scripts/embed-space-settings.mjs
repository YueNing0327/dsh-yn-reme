// Regenerate only the settings contribution inside the hand-written browser
// module. Never touch the standalone read-only panel plugin.
import { readFile, writeFile } from "node:fs/promises";
import { registerSpaceSettings } from "./space-settings.js";

const client = new URL("../client.js", import.meta.url);
const source = (await readFile(client, "utf8")).replaceAll("\r\n", "\n");
const body = registerSpaceSettings.toString().replaceAll("\r\n", "\n")
  .split("\n").map(line => line && "    " + line).join("\n");
const block = [
  "    // BEGIN generated space settings: node scripts/embed-space-settings.mjs --write",
  body,
  "    // END generated space settings",
].join("\n");

const anchor = "    function apply(ctx) {\n";
const original = source
  .replace(/^ {4}\/\/ BEGIN generated space settings:[\s\S]*?^ {4}\/\/ END generated space settings\n\n/m, "")
  .replace("      registerSpaceSettings(ctx, React);\n", "");
if (original.split(anchor).length !== 2) throw new Error("client.js: expected one apply(ctx)");
const result = original
  .replace(anchor, () => block + "\n\n" + anchor + "      registerSpaceSettings(ctx, React);\n")
  .replace('inject: ["slots", "connection"]', 'inject: ["slots", "connection", "configForms"]');
if (!result.includes('inject: ["slots", "connection", "configForms"]')) throw new Error("client.js: missing configForms injection");

if (process.argv[2] === "--write") await writeFile(client, result);
else if (process.argv[2] === "--output" && process.argv[3]) await writeFile(process.argv[3], result);
else if (source !== result) throw new Error("Run node scripts/embed-space-settings.mjs --write to refresh client.js");
