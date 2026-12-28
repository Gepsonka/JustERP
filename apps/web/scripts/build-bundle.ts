/**
 * Build one frontend module into a runtime bundle (ARCHITECTURE.md §17.5).
 *
 * Bundles `<package>/src/index.ts` (Vite library mode equivalent) into
 * a single self-contained ES module `dist/index.js` with the shared
 * dependencies external, then writes `dist/bundle.json` (manifest with
 * SHA-384 hashes, platform range, built-against shared versions, the
 * module's route paths and the optional navigation entries). The Platform
 * API install job and
 * `erp modules publish-frontend` validate and publish the directory.
 *
 *   pnpm --filter @justerp/module-crm build:bundle
 *   pnpm --filter @justerp/module-crm build:bundle -- --platform ">=0.1,<2"
 *   pnpm --filter @justerp/module-crm build:bundle -- --sign-key key.pem --key-id 2026-11
 *
 * Module authors declare the platform range and navigation in
 * `frontend/bundle.meta.json` next to the package (both optional):
 *
 *   { "platform": ">=0.1", "navigation": [{ "section": "Sales",
 *     "label": "Loyalty", "path": "/loyalty", "icon": "Gift" }] }
 */
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { build } from "esbuild";
import {
  exactExternalPlugin,
  rewriteSharedRequiresPlugin,
  SHARED_SPECIFIERS,
  sharedEntries,
} from "./shared-map.js";

const OUT_DIR_NAME = "dist";
const ENTRY_FILE = "index.js";
const MANIFEST_FILE = "bundle.json";

interface BundleMeta {
  platform?: string;
  navigation?: { section: string; label: string; path: string; icon?: string }[];
}

interface CliOptions {
  packageDir: string;
  platform: string | null;
  signKeyFile: string | null;
  keyId: string | null;
}

function parseArgs(argv: string[]): CliOptions {
  const options: CliOptions = {
    packageDir: resolve(process.cwd()),
    platform: null,
    signKeyFile: null,
    keyId: null,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index] as string;
    if (arg === "--platform") options.platform = argv[(index += 1)] as string;
    else if (arg === "--sign-key") options.signKeyFile = argv[(index += 1)] as string;
    else if (arg === "--key-id") options.keyId = argv[(index += 1)] as string;
    else if (arg === "--package-dir") options.packageDir = resolve(argv[(index += 1)] as string);
    else if (!arg.startsWith("--")) options.packageDir = resolve(arg);
    else throw new Error(`Unknown flag ${arg} (see the header comment).`);
  }
  return options;
}

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, "utf8"));
}

/** Module names from a `module.yaml` `depends:` list (mirrors `generate-modules.ts`). */
function parseDepends(manifest: string): string[] {
  const inline = /^depends:\s*\[(.*?)\]/m.exec(manifest)?.[1];
  const block = /^depends:\s*\n((?:[ \t]+-.*\n?)*)/m.exec(manifest)?.[1];
  const items =
    inline !== undefined
      ? inline.split(",").map((item) => item.trim())
      : (block ?? "").split("\n").map((line) => line.trim().replace(/^-\s*/, ""));
  return items
    .filter((item) => item.length > 0)
    .map((item) => item.split(/[\s<>=!~]/)[0] as string);
}

/** Module name and version from `modules/<name>/module.yaml`. */
function readModuleYaml(moduleDir: string): { name: string; version: string; depends: string[] } {
  const text = readFileSync(join(moduleDir, "module.yaml"), "utf8");
  const name = /^name:\s*(.+)$/m
    .exec(text)?.[1]
    ?.trim()
    .replace(/^["']|["']$/g, "");
  const version = /^version:\s*(.+)$/m
    .exec(text)?.[1]
    ?.trim()
    .replace(/^["']|["']$/g, "");
  if (typeof name !== "string" || name.length === 0) {
    throw new Error(`${moduleDir}/module.yaml needs a non-empty name.`);
  }
  if (typeof version !== "string" || version.length === 0) {
    throw new Error(`${moduleDir}/module.yaml needs a non-empty version.`);
  }
  return { name, version, depends: parseDepends(text) };
}

/**
 * The route paths the module registers, read by running it: the shell has to know a module's
 * pages when it cannot run the module, and a list written by hand would drift.
 */
async function readRoutes(entryPoint: string): Promise<string[]> {
  const scratch = mkdtempSync(join(tmpdir(), "justerp-routes-"));
  const outfile = join(scratch, "module.mjs");
  try {
    await build({
      entryPoints: [entryPoint],
      bundle: true,
      format: "esm",
      platform: "node",
      jsx: "automatic",
      outfile,
      loader: { ".css": "empty" },
      define: { "process.env.NODE_ENV": '"production"' },
      // Shared dependencies the module has not installed itself come from the shell's.
      nodePaths: [join(dirname(fileURLToPath(import.meta.url)), "..", "node_modules")],
      // For the CommonJS among the dependencies.
      banner: {
        js: 'import { createRequire } from "node:module";const require = createRequire(import.meta.url);',
      },
      logLevel: "silent",
    });
    const loaded = (await import(/* @vite-ignore */ pathToFileURL(outfile).href)) as {
      default?: { routes?: { path: string }[] };
    };
    return (loaded.default?.routes ?? []).map((route) => route.path);
  } catch (error) {
    throw new Error(
      `Cannot read the module's routes from ${entryPoint}: it must import without a browser. ` +
        (error instanceof Error ? error.message : String(error)),
    );
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

function sha384Sri(data: Uint8Array): string {
  return `sha384-${createHash("sha384").update(data).digest("base64")}`;
}

async function main(): Promise<void> {
  const options = parseArgs(process.argv.slice(2));
  const packageJson = readJson(join(options.packageDir, "package.json")) as { name?: unknown };
  if (typeof packageJson.name !== "string" || packageJson.name.length === 0) {
    throw new Error(`${options.packageDir}/package.json needs a non-empty "name".`);
  }
  // `modules/<name>/frontend` -> `modules/<name>`.
  const moduleDir = dirname(options.packageDir);
  const { name, version, depends } = readModuleYaml(moduleDir);
  const entryPoint = join(options.packageDir, "src", "index.ts");
  if (!existsSync(entryPoint)) {
    throw new Error(`No entry at ${entryPoint}: a frontend bundle needs src/index.ts.`);
  }
  let meta: BundleMeta = {};
  const metaPath = join(options.packageDir, "bundle.meta.json");
  if (existsSync(metaPath)) meta = readJson(metaPath) as BundleMeta;

  const outDir = join(options.packageDir, OUT_DIR_NAME);
  mkdirSync(outDir, { recursive: true });
  await build({
    entryPoints: [entryPoint],
    bundle: true,
    format: "esm",
    platform: "browser",
    target: "es2022",
    minify: true,
    jsx: "automatic",
    // Production branches only (mirrors `build-shared.ts`): development
    // CJS shims carry dynamic requires browsers reject.
    define: { "process.env.NODE_ENV": '"production"' },
    plugins: [
      exactExternalPlugin(SHARED_SPECIFIERS),
      rewriteSharedRequiresPlugin(SHARED_SPECIFIERS),
    ],
    outdir: outDir,
    entryNames: "index",
    logLevel: "warning",
  });

  // Every emitted file ships: the single JS entry plus any CSS the
  // module imported. Chunks must never appear (the loader imports one
  // verified file), so anything beyond index + assets is an error.
  const emitted = readdirSync(outDir).sort();
  const entryRel = emitted.includes(ENTRY_FILE) ? ENTRY_FILE : null;
  if (entryRel === null) {
    throw new Error(`${outDir} has no ${ENTRY_FILE} after bundling.`);
  }
  const unexpected = emitted.filter(
    (file) => file !== ENTRY_FILE && file !== MANIFEST_FILE && !file.endsWith(".css"),
  );
  if (unexpected.length > 0) {
    throw new Error(
      `Bundling emitted code-split chunks (${unexpected.join(", ")}): ` +
        `runtime bundles must be a single file (no dynamic imports of local code).`,
    );
  }
  const files = emitted
    .filter((file) => file !== MANIFEST_FILE)
    .map((file) => {
      const data = readFileSync(join(outDir, file));
      return { path: file, sha384: sha384Sri(data), size: data.length };
    });
  const shared: Record<string, string> = {};
  for (const entry of sharedEntries()) shared[entry.specifier] = entry.version;

  const manifest: Record<string, unknown> = {
    name,
    version,
    entry: ENTRY_FILE,
    files,
    depends,
    platform: options.platform ?? meta.platform ?? "",
    shared,
    navigation: meta.navigation ?? [],
    routes: await readRoutes(entryPoint),
  };
  if (options.signKeyFile !== null) {
    // Ed25519 over the raw entry bytes (mirrors `erp_core.frontend`):
    // the manifest carries only the base64 signature, never key material.
    const { createPrivateKey, sign } = await import("node:crypto");
    const entryBytes = readFileSync(join(outDir, ENTRY_FILE));
    const key = createPrivateKey(readFileSync(resolve(options.signKeyFile), "utf8"));
    const value = sign(null, entryBytes, key).toString("base64");
    manifest.signature = { keyId: options.keyId ?? "default", value };
  }
  writeFileSync(join(outDir, MANIFEST_FILE), `${JSON.stringify(manifest, null, 2)}\n`);
  console.log(`built ${name} ${version} into ${outDir} (${files.length} file(s))`);
}

await main();
// The module was run to read its routes: a timer or a connection it left open must not hold the
// build. (A failure ends the process without this.)
process.exit(0);
