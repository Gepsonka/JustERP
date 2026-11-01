/**
 * Build the shared-dependency ES modules (ARCHITECTURE.md §17.5, Phase 2).
 *
 * Bundles each bare specifier in `shared-map.ts` to
 * `apps/web/public/shared/<slug>-<version>.js` (ESM, minified) with every
 * *other* shared specifier external, so the files stay singletons behind
 * the import map. Then splices the generated import map into
 * `index.html` (before any module script) and writes
 * `src/shared/versions.ts` for the loader's range check.
 *
 *   pnpm --filter @justerp/web build:shared   build the shared files
 *
 * The script is incremental: when the versions, the map and the files
 * are all current it exits without running esbuild, so `pnpm dev` (which
 * runs it first) stays fast.
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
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
 * generated from their runtime keys (see `cjsEntrySource`).
 */
function isEsmSpecifier(specifier: string): boolean {
  const require = createRequire(WEB_DIR);
  const root =
    specifier.split("/").length > 1 && specifier.startsWith("@")
      ? specifier.split("/").slice(0, 2).join("/")
      : (specifier.split("/")[0] as string);
  try {
    const packageJson = JSON.parse(
      readFileSync(require.resolve(`${root}/package.json`), "utf8"),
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
  const require = createRequire(WEB_DIR);
  const namespace = require(require.resolve(specifier)) as Record<string, unknown>;
  const keys = new Set([...Object.keys(namespace)]);
  const fallback = (namespace as { default?: unknown }).default;
  if (typeof fallback === "object" && fallback !== null) {
    for (const key of Object.keys(fallback as Record<string, unknown>)) keys.add(key);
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
    plugins: [exactExternalPlugin(externals), rewriteSharedRequiresPlugin(SHARED_SPECIFIERS)],
    outfile: join(SHARED_DIR, entry.file),
    logLevel: "warning",
  });
}

function readIndexHtml(): string {
  return readFileSync(INDEX_HTML, "utf8");
}

/** Incremental fast path: map, versions module and files all current. */
function everythingCurrent(entries: SharedEntry[]): boolean {
  if (!importMapIsCurrent(readIndexHtml(), entries)) return false;
  let versions = "";
  try {
    versions = readFileSync(VERSIONS_TS, "utf8");
  } catch {
    return false;
  }
  if (versions !== renderVersionsModule(entries)) return false;
  return sharedFilesExist(SHARED_DIR, entries);
}

async function main(): Promise<void> {
  const entries = sharedEntries();
  if (everythingCurrent(entries)) {
    console.log("shared dependencies are up to date");
    return;
  }
  mkdirSync(SHARED_DIR, { recursive: true });
  mkdirSync(dirname(VERSIONS_TS), { recursive: true });
  const specifiers = entries.map((entry) => entry.specifier);
  for (const entry of entries) {
    const externals = specifiers.filter((specifier) => specifier !== entry.specifier);
    await buildEntry(entry, externals);
  }
  writeFileSync(INDEX_HTML, spliceImportMap(readIndexHtml(), entries));
  writeFileSync(VERSIONS_TS, renderVersionsModule(entries));
  // Browsers have no `require`: importing here (Node ESM, through the
  // same specifier map) proves the files carry no dynamic requires
  // before the shell serves them.
  const bySpecifier = new Map(entries.map((entry) => [entry.specifier, entry.file] as const));
  await smokeTestEsmFiles(
    entries.map((entry) => join(SHARED_DIR, entry.file)),
    (specifier) => join(SHARED_DIR, bySpecifier.get(specifier) as string),
  );
  console.log(`built ${entries.length} shared modules into public/shared/`);
}

await main();
