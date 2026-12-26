/**
 * Build the shared-dependency ES modules (ARCHITECTURE.md §17.5, Phase 2).
 *
 * Bundles each bare specifier in `shared-map.ts` to
 * `apps/web/public/shared/<slug>-<version>.js` (ESM, minified) with every
 * *other* shared specifier external, so the files stay singletons behind
 * the import map.
 *
 *   pnpm --filter @justerp/web build:shared -- --write   rebuild files and
 *     splice the generated import map into `index.html` (before any
 *     module script) plus `src/shared/versions.ts` for the loader's
 *     range check
 *
 * Without `--write` the tracked files (`index.html`, `versions.ts`) are
 * never touched: when they are out of date the script fails and tells
 * you to re-run with `--write`, so the dev server and e2e runs leave
 * the tree clean. When only the built files are missing they are
 * rebuilt without touching the tracked files.
 *
 * The script is incremental: when the versions, the map and the files
 * are all current it exits without running esbuild, so `pnpm dev` (which
 * runs it first) stays fast.
 */
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build, type BuildOptions } from "esbuild";
import {
  exactExternalPlugin,
  importMapIsCurrent,
  packageDir,
  rewriteSharedRequiresPlugin,
  SHARED_SPECIFIERS,
  sharedEntries,
  sharedFilesExist,
  sharedRouterProviderPlugin,
  smokeTestEsmFiles,
  spliceImportMap,
  renderVersionsModule,
  type SharedEntry,
} from "./shared-map.js";

const SCRIPTS_DIR = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = resolve(SCRIPTS_DIR, "..");
const REPO_ROOT = resolve(WEB_DIR, "..", "..");
const SHARED_DIR = join(WEB_DIR, "public", "shared");
const INDEX_HTML = join(WEB_DIR, "index.html");
const VERSIONS_TS = join(WEB_DIR, "src", "shared", "versions.ts");

/**
 * Whether the package behind `specifier` ships real ESM (`"type"` is
 * `"module"`): only then does `export *` produce static bindings.
 * CJS roots (`react`, `react-dom`, …) need an explicit re-export entry
 * generated from their runtime keys (see `cjsEntrySource`). Reads the
 * deterministic `packageDir`, never Node resolution (see `shared-map`).
 */
function isEsmSpecifier(specifier: string): boolean {
  try {
    const packageJson = JSON.parse(
      readFileSync(join(packageDir(specifier), "package.json"), "utf8"),
    ) as { type?: unknown };
    return packageJson.type === "module";
  } catch {
    return false;
  }
}

/**
 * Entry source re-exporting every runtime key of a CJS package as a
 * static binding. `export *` from CJS emits no exports at all (esbuild
 * cannot analyze React's dynamic assignments), which would leave the
 * shell and every runtime module without `useState` et al. The key
 * list is read from the installed package, so it tracks upgrades.
 */
function cjsEntrySource(specifier: string): string {
  // Resolve from the specifier's deterministic directory (transitives
  // from their parent): `require.resolve` from `WEB_DIR` would fall
  // through to the `.pnpm` hoist for transitives (react-router@5).
  const require = createRequire(join(resolveDirFor(specifier), "package.json"));
  const namespace = require(require.resolve(specifier)) as Record<string, unknown>;
  const keys = new Set([...Object.keys(namespace)]);
  const fallback = (namespace as { default?: unknown }).default;
  if (typeof fallback === "object" && fallback !== null) {
    for (const key of Object.keys(fallback)) keys.add(key);
  }
  const names = [...keys]
    .filter((name) => /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(name))
    .filter((name) => name !== "default" && name !== "__esModule")
    .sort();
  if (names.length === 0) throw new Error(`No exports found in shared dependency ${specifier}.`);
  return (
    `import * as __shared_ns from ${JSON.stringify(specifier)};\n` +
    `const { ${names.join(", ")} } = __shared_ns;\n` +
    `export { ${names.join(", ")} };\n` +
    `export default __shared_ns;\n`
  );
}

/** Directory bare `specifier` resolves from (transitives via their parent). */
function resolveDirFor(specifier: string): string {
  // `react-router` is transitive under pnpm: only its parent exposes it.
  if (specifier === "react-router") return packageDir("react-router-dom");
  return WEB_DIR;
}

/** Entry source for one shared specifier (stdin for re-exports). */
function entryFor(entry: SharedEntry): { stdin: BuildOptions["stdin"] } | { entry: string } {
  if (entry.specifier === "@justerp/engine") {
    return { entry: join(REPO_ROOT, "packages", "engine-web", "src", "index.ts") };
  }
  if (entry.specifier === "@justerp/ui") {
    return { entry: join(REPO_ROOT, "packages", "ui", "src", "index.ts") };
  }
  // CJS roots cannot `export *` (esbuild emits no bindings for them);
  // re-export their runtime keys explicitly instead.
  const contents = isEsmSpecifier(entry.specifier)
    ? `export * from ${JSON.stringify(entry.specifier)};`
    : cjsEntrySource(entry.specifier);
  return {
    stdin: { contents, resolveDir: resolveDirFor(entry.specifier), loader: "js" },
  };
}

async function buildEntry(entry: SharedEntry, externals: string[]): Promise<void> {
  const source = entryFor(entry);
  const stdin = "stdin" in source ? source.stdin : undefined;
  await build({
    ...(stdin !== undefined ? { stdin } : { entryPoints: [(source as { entry: string }).entry] }),
    bundle: true,
    format: "esm",
    platform: "browser",
    target: "es2022",
    minify: true,
    jsx: "automatic",
    // Production branches only: without this, development-only CJS
    // shims (with dynamic `require("react")` calls browsers reject)
    // survive dead-code elimination and break the shared file.
    define: { "process.env.NODE_ENV": '"production"' },
    plugins: [
      sharedRouterProviderPlugin(),
      exactExternalPlugin(externals),
      rewriteSharedRequiresPlugin(SHARED_SPECIFIERS),
    ],
    outfile: join(SHARED_DIR, entry.file),
    logLevel: "warning",
  });
}

function readIndexHtml(): string {
  return readFileSync(INDEX_HTML, "utf8");
}

/** Sources of the shared workspace packages, whose version never changes with their code. */
const WORKSPACE_SOURCES = [
  join(REPO_ROOT, "packages", "engine-web", "src"),
  join(REPO_ROOT, "packages", "ui", "src"),
  join(REPO_ROOT, "packages", "erp-core", "src", "erp_core", "i18n", "catalogs"),
  SCRIPTS_DIR,
];

/** True when no workspace source is newer than the files built from it. */
function builtAfterLastEdit(entries: SharedEntry[]): boolean {
  const oldestBuild = Math.min(
    ...entries.map((entry) => statSync(join(SHARED_DIR, entry.file)).mtimeMs),
  );
  return WORKSPACE_SOURCES.every((directory) =>
    readdirSync(directory, { recursive: true, withFileTypes: true })
      .filter((entry) => entry.isFile())
      .every((entry) => statSync(join(entry.parentPath, entry.name)).mtimeMs <= oldestBuild),
  );
}

/** Incremental fast path: map, versions module and files all current. */
function everythingCurrent(entries: SharedEntry[]): boolean {
  return (
    trackedFilesCurrent(entries) &&
    sharedFilesExist(SHARED_DIR, entries) &&
    builtAfterLastEdit(entries)
  );
}

/** True when the committed tracked files already match a fresh resolution. */
function trackedFilesCurrent(entries: SharedEntry[]): boolean {
  if (!importMapIsCurrent(readIndexHtml(), entries)) return false;
  let versions = "";
  try {
    versions = readFileSync(VERSIONS_TS, "utf8");
  } catch {
    return false;
  }
  return versions === renderVersionsModule(entries);
}

async function buildAll(entries: SharedEntry[]): Promise<void> {
  mkdirSync(SHARED_DIR, { recursive: true });
  mkdirSync(dirname(VERSIONS_TS), { recursive: true });
  const specifiers = entries.map((entry) => entry.specifier);
  for (const entry of entries) {
    const externals = specifiers.filter((specifier) => specifier !== entry.specifier);
    await buildEntry(entry, externals);
  }
  // Browsers have no `require`: importing here (Node ESM, through the
  // same specifier map) proves the files carry no dynamic requires
  // before the shell serves them.
  const bySpecifier = new Map(entries.map((entry) => [entry.specifier, entry.file] as const));
  await smokeTestEsmFiles(
    entries.map((entry) => join(SHARED_DIR, entry.file)),
    (specifier) => join(SHARED_DIR, bySpecifier.get(specifier) as string),
  );
}

async function main(): Promise<void> {
  const write = process.argv.includes("--write");
  const entries = sharedEntries();
  if (everythingCurrent(entries)) {
    console.log("shared dependencies are up to date");
    return;
  }
  if (!trackedFilesCurrent(entries)) {
    if (!write) {
      throw new Error(
        "Shared import map or versions module is out of date (fresh resolution differs " +
          "from the committed index.html / src/shared/versions.ts). " +
          "Regenerate with `pnpm --filter @justerp/web build:shared -- --write`.",
      );
    }
    await buildAll(entries);
    writeFileSync(INDEX_HTML, spliceImportMap(readIndexHtml(), entries));
    writeFileSync(VERSIONS_TS, renderVersionsModule(entries));
    console.log(`built ${entries.length} shared modules into public/shared/`);
    return;
  }
  // Tracked files are current; only the (untracked) built files are
  // missing or older than the workspace sources: rebuild them without touching the tracked files so `dev`
  // and e2e runs leave the tree clean.
  await buildAll(entries);
  console.log(`built ${entries.length} shared modules into public/shared/`);
}

await main();
