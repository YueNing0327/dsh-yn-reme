import { execFile } from "node:child_process";
import assert from "node:assert/strict";
import {
  cp,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rm,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const root = fileURLToPath(new URL("..", import.meta.url));
const manifest = JSON.parse(
  await readFile(path.join(root, "package.json"), "utf8"),
);
const temporaryDirectory = await mkdtemp(
  path.join(tmpdir(), "steno-dsh-package-"),
);
const releases = [
  { dsh: "0.1.7-rc.2", cordis: "4.0.4", loader: "1.0.5", schema: "3.18.4" },
  { dsh: "0.2.0-rc.2", cordis: "4.0.4", loader: "1.0.5", schema: "3.18.4" },
  {
    dsh: "0.2.1-alpha.2",
    cordis: "4.0.5-alpha.1",
    loader: "1.0.6-alpha.1",
    schema: "3.18.5-alpha.1",
  },
  {
    dsh: "0.2.1-alpha.4",
    cordis: "4.0.5-alpha.2",
    loader: "1.0.6-alpha.2",
    schema: "3.18.5-alpha.2",
  },
  { dsh: "0.2.1-rc.2", cordis: "4.0.5", loader: "1.0.6", schema: "3.18.5" },
  {
    dsh: "0.2.2-alpha.2",
    cordis: "4.0.6-alpha.1",
    loader: "1.0.7-alpha.1",
    schema: "3.18.6-alpha.1",
    separateExecutor: true,
  },
];

// `npm` is `npm.cmd` on Windows, which execFile cannot launch directly; the
// script runs the npm CLI through node instead, using the path npm exported to
// this process.
const npmCommand = process.env.npm_execpath
  ? [process.execPath, [process.env.npm_execpath]]
  : ["npm", []];

async function run(command, args, cwd, label = "command") {
  try {
    return await execFileAsync(command, args, {
      cwd,
      maxBuffer: 10 * 1024 * 1024,
    });
  } catch (error) {
    const stdout = String(error.stdout ?? "");
    const stderr = String(error.stderr ?? "");
    const combined = `${stdout}\n${stderr}`;
    // The raw TAP buffer is far too large for a CI log and hides which step
    // failed. Report the failing cases and a short tail instead.
    const lines = combined.split("\n");
    const failures = lines
      .flatMap((line, index) =>
        /^not ok \d+ - |^✖ /.test(line.trim())
          ? [lines.slice(index, index + 24).join("\n")]
          : [],
      )
      .slice(0, 8);
    const tail = combined.trim().split("\n").slice(-40).join("\n");
    process.stderr.write(
      `\n[test-package] ${label} failed (exit ${error.code ?? "error"})\n`,
    );
    if (failures.length > 0)
      process.stderr.write(
        `[test-package] failing tests:\n${failures.join("\n")}\n`,
      );
    if (tail) process.stderr.write(`[test-package] last output:\n${tail}\n`);
    // A short error keeps Node's unhandled-rejection dump readable; the large
    // stdout/stderr buffers stay out of it.
    const failure = new Error(`${label} failed: ${error.message}`);
    failure.code = error.code;
    throw failure;
  }
}

/** Run the npm CLI on the platform this check runs on. */
function runNpm(args, cwd, label = "npm") {
  return run(npmCommand[0], [...npmCommand[1], ...args], cwd, label);
}

try {
  const { stdout } = await runNpm(
    [
      "pack",
      "--json",
      "--pack-destination",
      temporaryDirectory,
    ],
    root,
    "npm pack",
  );
  const [result] = JSON.parse(stdout);
  process.stdout.write(`Testing ${result.filename} (${result.integrity})\n`);
  const files = new Set(result.files.map(({ path: file }) => file));
  for (const file of [
    "index.mjs",
    "client.js",
    "plugins/dsh-steno-plugin/package/index.mjs",
    "plugins/dsh-steno-plugin/package/client-core/index.mjs",
    "plugins/dsh-memory-panel/package/lib/index.js",
    "plugins/dsh-memory-panel/package/lib/client.js",
    "scripts/migrate-spaces.mjs",
    "cordis.patch.yml",
    "README.md",
    "docs/environment.md",
    "figures/reme-status-overview.png",
  ]) {
    assert.ok(files.has(file), `missing ${file}`);
  }
  assert.ok(![...files].some((file) => file.includes("openclaw")));
  assert.ok(![...files].some((file) => /^dist\//.test(file)));

  for (const release of releases) {
    const consumer = path.join(temporaryDirectory, release.dsh);
    await mkdir(consumer);
    const dependencies = Object.fromEntries(
      Object.entries(manifest.devDependencies)
        .filter(
          ([name]) =>
            name.startsWith("@deepseek-ai/") ||
            [
              "typescript",
              "esbuild",
              "react",
              "react-test-renderer",
              "semver",
              "@types/react",
              "@types/node",
            ].includes(name),
        )
        .map(([name, version]) => [
          name,
          name.startsWith("@deepseek-ai/dsh-") ? release.dsh : version,
        ]),
    );
    Object.assign(dependencies, {
      "@deepseek-ai/cordis": release.cordis,
      "@deepseek-ai/cordis-plugin-loader": release.loader,
      "@deepseek-ai/schemastery": release.schema,
      [manifest.name]: path.join(temporaryDirectory, result.filename),
    });
    if (release.separateExecutor) {
      dependencies["@deepseek-ai/dsh-tool-executor-native"] = release.dsh;
    }
    await writeFile(
      path.join(consumer, "package.json"),
      JSON.stringify({ private: true, type: "module", dependencies }),
    );
    // Install as a consumer with normal peer resolution, then check the shipped artifact.
    await runNpm(
      [
        "install",
        "--ignore-scripts",
        "--no-audit",
        "--no-fund",
        "--fetch-retries=0",
        "--fetch-timeout=30000",
      ],
      consumer,
      `install DSH ${release.dsh}`,
    );
    await run(
      process.execPath,
      [
        "--input-type=module",
        "--eval",
        `
      const plugin = await import(${JSON.stringify(manifest.name)});
      if (typeof plugin.apply !== "function" || !plugin.inject?.includes("tools")
          || !plugin.inject.includes("sessions") || !plugin.Config?.dict?.spaces?.meta?.volatile)
        throw new Error("missing Host plugin exports");
    `,
      ],
      consumer,
      `import DSH ${release.dsh}`,
    );

    // The legacy TypeScript adapter is not a runtime dependency. Only now,
    // after the standalone import, add its sources and build its tests' dist.
    const installed = path.join(consumer, "node_modules", manifest.name);
    for (const file of [
      "src",
      "tests",
      "plugins/dsh-steno-plugin/test",
      "plugins/dsh-memory-panel/test",
      "tsconfig.json",
      "scripts/build-client.mjs",
    ]) {
      await cp(path.join(root, file), path.join(installed, file), {
        recursive: true,
      });
    }
    await runNpm(
      ["run", "build:legacy"],
      installed,
      `build legacy DSH ${release.dsh}`,
    );
    const testFiles = (await readdir(path.join(installed, "tests")))
      .filter((file) => file.endsWith(".test.mjs"))
      .map((file) => path.join("tests", file));
    testFiles.push(
      "plugins/dsh-steno-plugin/test/acceptance.mjs",
      "plugins/dsh-memory-panel/test/acceptance.mjs",
    );
    const tested = await run(
      process.execPath,
      [
        "--test",
        "--test-reporter=tap",
        // Limit independent test file processes on Windows, where a file
        // watcher can briefly retain a handle on just-closed temp queues.
        ...(process.platform === "win32" ? ["--test-concurrency=4"] : []),
        ...testFiles,
      ],
      installed,
      `tests DSH ${release.dsh}`,
    );
    const metric = (name) =>
      Number(new RegExp(`^# ${name} (\\d+)`, "m").exec(tested.stdout)?.[1]);
    assert.ok(metric("pass") > 0);
    assert.equal(metric("fail"), 0);
    assert.equal(metric("cancelled"), 0);
    process.stdout.write(
      `DSH ${release.dsh}: packed import, legacy build; ${metric(
        "pass",
      )} passed, ${metric("skipped")} skipped\n`,
    );
  }
} finally {
  await rm(temporaryDirectory, { force: true, recursive: true, maxRetries: 8 });
}
