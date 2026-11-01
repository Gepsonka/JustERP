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
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build, type BuildOptions } from "esbuild";
import {
  exactExternalPlugin,
  importMapIsCurrent,
  packageDir,
  sharedEntries,
  sharedFilesExist,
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

/** Entry source for one shared specifier (stdin for re-exports). */
function entryFor(entry: SharedEntry): { stdin: BuildOptions["stdin"] } | { entry: string } {
  // Subpath re-exports (`react-dom/client`, `react/jsx-runtime`) stay
  // tiny files that delegate to the full shared modules through the
  // import map, so every graph shares one instance of each package.
  if (entry.specifier === "react-dom/client") {
    return {
      stdin: {
        contents: 'export * from "react-dom/client";',
        resolveDir: WEB_DIR,
        loader: "js",
      },
    };
  }
  if (entry.specifier === "react/jsx-runtime") {
    return {
      stdin: {
        contents: 'export * from "react/jsx-runtime";',
        resolveDir: WEB_DIR,
        loader: "js",
      },
    };
  }
  if (entry.specifier === "react-router") {
    return {
      stdin: {
        contents: 'export * from "react-router";',
        // Transitive under pnpm: only its parent exposes it.
        resolveDir: packageDir("react-router-dom"),
        loader: "js",
      },
    };
  }
  if (entry.specifier === "@justerp/engine") {
    return { entry: join(REPO_ROOT, "packages", "engine-web", "src", "index.ts") };
  }
  if (entry.specifier === "@justerp/ui") {
    return { entry: join(REPO_ROOT, "packages", "ui", "src", "index.ts") };
  }
  return {
    stdin: {
      contents: `export * from ${JSON.stringify(entry.specifier)};`,
      resolveDir: WEB_DIR,
      loader: "js",
    },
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
    plugins: [exactExternalPlugin(externals)],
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
  console.log(`built ${entries.length} shared modules into public/shared/`);
}

await main();
