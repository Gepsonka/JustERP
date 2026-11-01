/**
 * Shared frontend dependencies (ARCHITECTURE.md §17.5, Phase 2).
 *
 * Runtime module bundles leave these bare specifiers external; the web
 * shell serves each one as a versioned ES module under `/shared/` and
 * maps the bare specifiers to them with an inline import map in
 * `index.html` (before any module script). This module is pure (no
 * esbuild, no FS writes beyond reading installed `package.json`
 * versions) so `vite.config.ts` and the freshness test can import it.
 */

import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { Plugin } from "esbuild";

const SCRIPTS_DIR = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = resolve(SCRIPTS_DIR, "..");

/** Bare specifiers a bundle must leave external (mirrors `erp_core.frontend`). */
export const SHARED_SPECIFIERS: readonly string[] = [
  "react",
  "react-dom",
  "react-dom/client",
  "react/jsx-runtime",
  "@justerp/engine",
  "@justerp/ui",
  "lucide-react",
  "@tanstack/react-query",
  "@tanstack/react-router",
  "@tanstack/react-table",
  "@tanstack/react-virtual",
  // The shell routes on react-router-dom: runtime pages render inside
  // its tree, so router hooks need the same copies, not bundled ones.
  "react-router-dom",
  "react-router",
];

/** One shared dependency: specifier, served file and installed version. */
export interface SharedEntry {
  /** Bare specifier, e.g. `react-dom/client`. */
  specifier: string;
  /** Installed version, e.g. `19.3.1`. */
  version: string;
  /** Served file under `/shared/`, e.g. `react-dom-client-19.3.1.js`. */
  file: string;
}

/** File-safe slug for a specifier: `@justerp/engine` -> `justerp-engine`. */
export function sharedFileSlug(specifier: string): string {
  return specifier.replace(/^@/, "").replace(/[^A-Za-z0-9]+/g, "-");
}

/**
 * Read the installed version of `specifier`, trying the web app's tree
 * first and then every directory in `extraBases` (transitive packages
 * such as `react-router`, which pnpm only exposes to its parent
 * `react-router-dom`, resolve from their parent's directory).
 */
export function installedVersion(specifier: string, extraBases: readonly string[] = []): string {
  const root =
    specifier.split("/").length > 1 && specifier.startsWith("@")
      ? specifier.split("/").slice(0, 2).join("/")
      : (specifier.split("/")[0] as string);
  const bases = [WEB_DIR, ...extraBases];
  const failures: string[] = [];
  for (const base of bases) {
    const require = createRequire(join(base, "package.json"));
    try {
      return readVersion(require.resolve(`${root}/package.json`), specifier);
    } catch (error) {
      failures.push((error as Error).message);
    }
    try {
      // Workspace packages export only `.`: resolve the entry and walk up.
      const entry = require.resolve(root);
      let dir = dirname(entry);
      while (!existsSync(join(dir, "package.json"))) {
        const parent = dirname(dir);
        if (parent === dir) break;
        dir = parent;
      }
      if (existsSync(join(dir, "package.json"))) {
        return readVersion(join(dir, "package.json"), specifier);
      }
    } catch (error) {
      failures.push((error as Error).message);
    }
  }
  throw new Error(
    `Cannot read an installed version for shared dependency ${specifier}: ${failures.join(" / ")}`,
  );
}

function readVersion(packagePath: string, specifier: string): string {
  const parsed: unknown = JSON.parse(readFileSync(packagePath, "utf8"));
  const version =
    typeof parsed === "object" && parsed !== null
      ? (parsed as { version?: unknown }).version
      : undefined;
  if (typeof version !== "string" || version.length === 0) {
    throw new Error(`Cannot read an installed version for shared dependency ${specifier}.`);
  }
  return version;
}

/** Every shared dependency with its installed version and served file. */
export function sharedEntries(): SharedEntry[] {
  const bases: string[] = [];
  return SHARED_SPECIFIERS.map((specifier) => {
    const version = installedVersion(specifier, bases);
    // Later specifiers resolve from earlier packages too (transitives).
    bases.push(packageDir(specifier));
    return { specifier, version, file: `${sharedFileSlug(specifier)}-${version}.js` };
  });
}

/** Directory holding `specifier`'s `package.json` (for transitive resolution). */
export function packageDir(specifier: string): string {
  const require = createRequire(join(WEB_DIR, "package.json"));
  const root =
    specifier.split("/").length > 1 && specifier.startsWith("@")
      ? specifier.split("/").slice(0, 2).join("/")
      : (specifier.split("/")[0] as string);
  try {
    return dirname(require.resolve(`${root}/package.json`));
  } catch {
    const entry = require.resolve(root);
    let dir = dirname(entry);
    while (!existsSync(join(dir, "package.json"))) {
      const parent = dirname(dir);
      if (parent === dir) throw new Error(`Cannot locate package.json for ${specifier}.`);
      dir = parent;
    }
    return dir;
  }
}

/** Absolute URL path serving one shared file. */
export function sharedUrl(entry: SharedEntry): string {
  return `/shared/${entry.file}`;
}

/** Render the inline import-map JSON for `index.html` (sorted, stable). */
export function renderImportMap(entries: readonly SharedEntry[]): string {
  const imports: Record<string, string> = {};
  for (const entry of [...entries].sort((a, b) => a.specifier.localeCompare(b.specifier))) {
    imports[entry.specifier] = sharedUrl(entry);
  }
  return JSON.stringify({ imports }, null, 2);
}

/** Render `src/shared/versions.ts` (versions the loader range-checks). */
export function renderVersionsModule(entries: readonly SharedEntry[]): string {
  const sorted = [...entries].sort((a, b) => a.specifier.localeCompare(b.specifier));
  const lines = sorted.map(
    (entry) => `  ${JSON.stringify(entry.specifier)}: ${JSON.stringify(entry.version)},`,
  );
  return [
    "// GENERATED by apps/web/scripts/build-shared.ts — do not edit.",
    "// Regenerate with `pnpm --filter @justerp/web build:shared`.",
    "",
    "/** Shared-dependency versions the shell serves (import map URLs). */",
    "export const SHARED_VERSIONS: Record<string, string> = {",
    ...lines,
    "};",
    "",
  ].join("\n");
}

/** Markers fencing the generated import map inside `index.html`. */
export const IMPORT_MAP_START = "<!-- shared-import-map:start -->";
export const IMPORT_MAP_END = "<!-- shared-import-map:end -->";

/** Render the full `<script type="importmap">` block for `index.html`. */
export function renderImportMapScript(entries: readonly SharedEntry[]): string {
  const lines = [
    IMPORT_MAP_START,
    '<script type="importmap">',
    renderImportMap(entries),
    "</script>",
    IMPORT_MAP_END,
  ];
  return lines.join("\n");
}

/** True when `index.html` already carries the map for `entries`. */
export function importMapIsCurrent(indexHtml: string, entries: readonly SharedEntry[]): boolean {
  const start = indexHtml.indexOf(IMPORT_MAP_START);
  const end = indexHtml.indexOf(IMPORT_MAP_END);
  if (start === -1 || end === -1 || end < start) return false;
  const block = indexHtml.slice(start, end + IMPORT_MAP_END.length);
  return block === renderImportMapScript(entries);
}

/** Splice the generated map into `index.html` (replacing the old block). */
export function spliceImportMap(indexHtml: string, entries: readonly SharedEntry[]): string {
  const start = indexHtml.indexOf(IMPORT_MAP_START);
  const end = indexHtml.indexOf(IMPORT_MAP_END);
  if (start === -1 || end === -1 || end < start) {
    throw new Error(
      "index.html carries no shared import-map block: restore the markers from git.",
    );
  }
  return (
    indexHtml.slice(0, start) +
    renderImportMapScript(entries) +
    indexHtml.slice(end + IMPORT_MAP_END.length)
  );
}

/**
 * Mark exactly the shared specifiers external — never their subpaths.
 * esbuild's `external` option parent-matches (`react-dom` swallows
 * `react-dom/client`), which would leave subpath entries unbundled; an
 * exact-match resolve plugin keeps `react` external while the
 * `react-dom/client` entry still bundles its own reconciler copy.
 * Every reconciler copy shares the singleton `react`, which is the
 * invariant hooks rely on.
 */
export function exactExternalPlugin(specifiers: readonly string[]): Plugin {
  const filters = specifiers.map(
    (specifier) => new RegExp(`^${specifier.replace(/[^A-Za-z0-9]/g, "\\$&")}$`),
  );
  return {
    name: "exact-external-shared",
    setup(pluginBuild) {
      for (const filter of filters) {
        pluginBuild.onResolve({ filter }, (args) => ({ path: args.path, external: true }));
      }
    },
  };
}

/** Versioned `/shared/` URLs by bare specifier (for `vite.config.ts`). */
export function sharedPaths(entries: readonly SharedEntry[]): Record<string, string> {
  const paths: Record<string, string> = {};
  for (const entry of entries) paths[entry.specifier] = sharedUrl(entry);
  return paths;
}

/** True when every shared file exists in `dir` (skip expensive rebuilds). */
export function sharedFilesExist(dir: string, entries: readonly SharedEntry[]): boolean {
  return entries.every((entry) => existsSync(join(dir, entry.file)));
}
