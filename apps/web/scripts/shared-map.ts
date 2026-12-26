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

import { existsSync, readFileSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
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

/** Package name for a specifier: `react-dom/client` -> `react-dom`. */
export function packageRoot(specifier: string): string {
  return specifier.startsWith("@")
    ? specifier.split("/").slice(0, 2).join("/")
    : (specifier.split("/")[0] as string);
}

/**
 * Transitive shared roots pnpm only exposes to their parent, never to
 * the web app itself. They resolve from the parent's installed
 * directory (e.g. `react-router` from `react-router-dom`), never
 * through Node's `NODE_PATH` / `.pnpm` virtual hoist, which picks an
 * unrelated copy (docs' `react-router@5`) non-deterministically.
 */
const TRANSITIVE_PARENTS: Record<string, string> = {
  "react-router": "react-router-dom",
};

/** Installed directory for a direct web dependency (symlink-resolved). */
function directPackageDir(root: string): string {
  const link = join(WEB_DIR, "node_modules", root);
  if (!existsSync(join(link, "package.json"))) {
    throw new Error(
      `Cannot locate installed package ${root} under apps/web/node_modules: ` +
        `is it still a dependency of @justerp/web?`,
    );
  }
  try {
    return realpathSync(link);
  } catch {
    return link;
  }
}

/**
 * Read the installed version of `specifier` from the web app's own
 * `node_modules` (transitives from their parent's directory), never
 * through the virtual hoist, so incremental and frozen installs agree.
 */
export function installedVersion(specifier: string): string {
  return readVersion(join(packageDir(specifier), "package.json"), specifier);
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
  return SHARED_SPECIFIERS.map((specifier) => {
    const version = installedVersion(specifier);
    return { specifier, version, file: `${sharedFileSlug(specifier)}-${version}.js` };
  });
}

/**
 * Directory holding `specifier`'s `package.json`, resolved from the web
 * app's own `node_modules` (transitives from their parent). Never uses
 * Node resolution, so `NODE_PATH` / `.pnpm/node_modules` hoists cannot
 * leak an unrelated copy (e.g. docs' `react-router@5`) into the shell.
 */
export function packageDir(specifier: string): string {
  const root = packageRoot(specifier);
  const parent = TRANSITIVE_PARENTS[root];
  if (parent !== undefined) {
    const parentReal = directPackageDir(parent);
    const sibling = join(dirname(parentReal), root);
    if (!existsSync(join(sibling, "package.json"))) {
      throw new Error(
        `Cannot locate transitive shared dependency ${specifier} next to its parent ${parent}.`,
      );
    }
    try {
      return realpathSync(sibling);
    } catch {
      return sibling;
    }
  }
  return directPackageDir(root);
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
  const lines = sorted.map((entry) => {
    // Prettier-clean: bare keys where they are valid identifiers.
    const key = /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(entry.specifier)
      ? entry.specifier
      : JSON.stringify(entry.specifier);
    return `  ${key}: ${JSON.stringify(entry.version)},`;
  });
  return [
    "// GENERATED by apps/web/scripts/build-shared.ts — do not edit.",
    "// Regenerate with `pnpm --filter @justerp/web build:shared -- --write`.",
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

/**
 * True when `index.html` already carries the map for `entries`.
 * Compares parsed JSON (not bytes): Prettier may reflow the inline
 * block without changing what the browser resolves.
 */
export function importMapIsCurrent(indexHtml: string, entries: readonly SharedEntry[]): boolean {
  const start = indexHtml.indexOf(IMPORT_MAP_START);
  const end = indexHtml.indexOf(IMPORT_MAP_END);
  if (start === -1 || end === -1 || end < start) return false;
  const block = indexHtml.slice(start, end);
  const open = block.indexOf('<script type="importmap">');
  const close = block.indexOf("</script>");
  if (open === -1 || close === -1 || close < open) return false;
  let current: unknown;
  try {
    current = JSON.parse(block.slice(open + '<script type="importmap">'.length, close));
  } catch {
    return false;
  }
  const wanted: unknown = JSON.parse(renderImportMap(entries));
  return JSON.stringify(current) === JSON.stringify(wanted);
}

/** Splice the generated map into `index.html` (replacing the old block). */
export function spliceImportMap(indexHtml: string, entries: readonly SharedEntry[]): string {
  const start = indexHtml.indexOf(IMPORT_MAP_START);
  const end = indexHtml.indexOf(IMPORT_MAP_END);
  if (start === -1 || end === -1 || end < start) {
    throw new Error("index.html carries no shared import-map block: restore the markers from git.");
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

/**
 * `react-router-dom` takes `RouterProvider` from `react-router/dom`, a
 * subpath that brings a second copy of the router's contexts when it is
 * bundled: hooks from the shared `react-router` would not see that router.
 * This stands in for the subpath, with the same thin wrapper around the
 * shared copy. `HydratedRouter` is for server rendering, which the shell
 * does not do.
 */
export function sharedRouterProviderPlugin(): Plugin {
  return {
    name: "shared-router-provider",
    setup(pluginBuild) {
      pluginBuild.onResolve({ filter: /^react-router\/dom$/ }, (args) => ({
        path: args.path,
        namespace: "shared-router-provider",
      }));
      pluginBuild.onLoad({ filter: /.*/, namespace: "shared-router-provider" }, () => ({
        loader: "js",
        contents: [
          'import { createElement } from "react";',
          'import { flushSync } from "react-dom";',
          'import { RouterProvider as SharedRouterProvider } from "react-router";',
          "export function RouterProvider(props) {",
          "  return createElement(SharedRouterProvider, { flushSync, ...props });",
          "}",
          "export function HydratedRouter() {",
          '  throw new Error("HydratedRouter needs server rendering, which JustERP does not use.");',
          "}",
        ].join("\n"),
      }));
    },
  };
}

/**
 * Rewrite top-level CJS `require("<shared>")` calls into static imports.
 *
 * esbuild keeps `require` calls inside lazily-wrapped CJS (React's
 * `react-dom.production.js`, the router dists, …) dynamic, and browsers
 * reject dynamic `require` outright — the shared file would throw on
 * first use. The rewritten files are machine-generated CJS with stable
 * `var Name = require("<pkg>")` heads; anything else stays untouched.
 * Only the shared specifiers are rewritten (everything else keeps
 * bundling from `node_modules`).
 */
export function rewriteSharedRequiresPlugin(specifiers: readonly string[]): Plugin {
  const names = new Set(specifiers);
  // Declarators, not whole statements: CJS heads declare several
  // requires in one `var` (`var Scheduler = require("scheduler"),` +
  // `React = require("react"), …`), so each `Name = require("<pkg>")`
  // fragment is swapped for an alias of a hoisted static import.
  const pattern = /([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*require\(("[^"]+"|'[^']+')\)/g;
  return {
    name: "rewrite-shared-requires",
    setup(pluginBuild) {
      pluginBuild.onLoad({ filter: /\.(js|cjs|mjs)$/ }, async (args) => {
        if (!args.path.includes("node_modules")) return undefined;
        const { readFile } = await import("node:fs/promises");
        const text = await readFile(args.path, "utf8");
        if (!text.includes("require(")) return undefined;
        const aliases = new Map<string, string>();
        let counter = 0;
        const rewritten = text.replace(pattern, (fragment, name: string, quoted: string) => {
          const specifier = quoted.slice(1, -1);
          if (!names.has(specifier)) return fragment;
          let alias = aliases.get(specifier);
          if (alias === undefined) {
            alias = `__shared_require_${counter++}`;
            aliases.set(specifier, alias);
          }
          return `${name} = ${alias}`;
        });
        if (aliases.size === 0) return undefined;
        const imports = [...aliases].map(
          ([specifier, alias]) => `import * as ${alias} from ${JSON.stringify(specifier)};`,
        );
        return { contents: `${imports.join("\n")}\n${rewritten}`, loader: "js" };
      });
    },
  };
}

/**
 * Smoke-import built files in Node ESM through the import map: a resolve
 * hook maps every shared specifier to its built file, mirroring the
 * shell's import map. Like browsers, Node ESM has no `require` global,
 * so a file keeping a dynamic `require` throws here exactly as it would
 * in the shell. Fails the build loudly (on upgrades that add new CJS
 * shapes) instead of shipping a broken shared module.
 */
export async function smokeTestEsmFiles(
  files: readonly string[],
  fromSpecifier: (specifier: string) => string,
): Promise<void> {
  const { execFile } = await import("node:child_process");
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { promisify } = await import("node:util");
  const run = promisify(execFile);
  const dir = mkdtempSync(join(tmpdir(), "justerp-shared-smoke-"));
  const map: Record<string, string> = {};
  for (const specifier of SHARED_SPECIFIERS) map[specifier] = fromSpecifier(specifier);
  writeFileSync(
    join(dir, "hooks.mjs"),
    [
      `import { pathToFileURL } from "node:url";`,
      `const map = JSON.parse(process.env.JUSTERP_SHARED_SMOKE_MAP ?? "{}");`,
      `export async function resolve(specifier, context, next) {`,
      `  if (Object.hasOwn(map, specifier)) {`,
      `    return { url: pathToFileURL(map[specifier]).href, shortCircuit: true };`,
      `  }`,
      `  return next(specifier, context);`,
      `}`,
      ``,
    ].join("\n"),
  );
  for (const file of files) {
    try {
      await run(
        process.execPath,
        [
          "--input-type=module",
          "--eval",
          [
            `import { pathToFileURL } from "node:url";`,
            `import { register } from "node:module";`,
            `register(${JSON.stringify(pathToFileURL(join(dir, "hooks.mjs")).href)});`,
            `await import(${JSON.stringify(pathToFileURL(file).href)});`,
          ].join("\n"),
        ],
        { env: { ...process.env, JUSTERP_SHARED_SMOKE_MAP: JSON.stringify(map) } },
      );
    } catch (error) {
      const detail = (error as { stderr?: string }).stderr ?? String(error);
      throw new Error(`${file} cannot be imported without require(): ${detail.slice(0, 500)}`);
    }
  }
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
