/**
 * Catalog loading and lookup (issue 254 §2): one ICU MessageFormat JSON
 * per language, lazy-loaded per language so the initial bundle stays
 * small. Kernel catalogs ship with `@justerp/engine` (same files the
 * Python side reads as package data); module catalogs register through
 * the module definition and load only when the module is in the build.
 * A module catalog can never override a kernel string: kernel keys win,
 * always. Translation itself is synchronous over preloaded messages (see
 * `provider.tsx`); this module owns loading and merging. The files of one
 * language load at the same time, and one that fails leaves the others.
 */

import englishSource from "../../../erp-core/src/erp_core/i18n/catalogs/en.json";
import { fallbackChain } from "./registry.js";

export type Catalog = Record<string, string>;
export type CatalogLoader = () => Promise<{ default: Catalog } | Catalog>;

/** Static English source catalog (fallback when no provider is mounted). */
const { _meta: _ignored, ...englishMessages } = englishSource as Record<string, unknown>;
export const englishCatalog: Catalog = englishMessages as Catalog;

/**
 * Kernel catalog loaders, one chunk per language. The APP registers them at startup
 * (`registerKernelCatalogs(import.meta.glob(...))` in `apps/web/src/i18n/kernelCatalogs.ts`):
 * this package is also built by esbuild into the shared modules that runtime-loaded bundles import
 * (issue 67), where `import.meta.glob` does not exist, so the library never calls a bundler API.
 * Without registration only the static English source is available (the provider falls back to it).
 */
let kernelLoaders: Record<string, CatalogLoader> = {};

/** Register the kernel catalog loaders (path ending in `<language>.json` -> loader). */
export function registerKernelCatalogs(loaders: Record<string, CatalogLoader>): void {
  kernelLoaders = loaders;
}

/** Module catalog loaders by module name. */
export type ModuleCatalogs = ReadonlyMap<string, Record<string, CatalogLoader>>;

/** Module catalog loaders registered by frontend modules; replaced, never changed. */
let moduleLoaders: ModuleCatalogs = new Map();
const moduleListeners = new Set<() => void>();

function setModuleLoaders(next: ModuleCatalogs): void {
  moduleLoaders = next;
  for (const listener of moduleListeners) listener();
}

/**
 * Register a module's catalog loaders (called from the module's
 * `index.ts`, e.g. `registerModuleCatalogs("crm", import.meta.glob(...))`).
 * Only `<module>.`-namespaced keys are ever read from them.
 */
export function registerModuleCatalogs(
  module: string,
  loaders: Record<string, CatalogLoader>,
): void {
  setModuleLoaders(new Map(moduleLoaders).set(module, loaders));
}

/**
 * Follow registrations: a module loaded at run time (issue 67) brings its texts after the app has
 * started. Returns the unsubscribe function, for `useSyncExternalStore`.
 */
export function subscribeModuleCatalogs(listener: () => void): () => void {
  moduleListeners.add(listener);
  return () => {
    moduleListeners.delete(listener);
  };
}

/** What is registered now: a new object after every registration. */
export function moduleCatalogs(): ModuleCatalogs {
  return moduleLoaders;
}

/** Module namespaces with registered loaders (for preloading). */
export function registeredModules(): string[] {
  return [...moduleLoaders.keys()];
}

function pathLanguage(path: string): string | null {
  const match = /([^/]+)\.json$/.exec(path);
  return match?.[1] ?? null;
}

function unwrap(raw: { default: Catalog } | Catalog): Catalog {
  return "default" in raw && typeof raw.default === "object" ? raw.default : (raw as Catalog);
}

/** The kernel's name among the sources of a load; every other source is a module. */
export const KERNEL_SOURCE = "";

/** One language being loaded. */
export interface CatalogLoad {
  /** The kernel and the modules asked for. */
  sources: readonly string[];
  /**
   * Sources whose files are all in, or have failed. The kernel is one of them as soon as the
   * language's own files are: its English is bundled, so nothing waits for that file.
   */
  arrived: ReadonlySet<string>;
  /** The merged texts of the files that are in, of `only` those sources when given. */
  texts: (only?: ReadonlySet<string>) => Catalog;
  /** Settles when every file is in or has failed; never rejects. */
  done: Promise<void>;
}

/**
 * Start loading the catalogs of a language: per chain tag (`pt-BR` → `pt` → `en`) the kernel file
 * and each module's file, all at the same time. `onArrive` runs after each file.
 */
export function startCatalogLoad(
  language: string,
  modules: readonly string[],
  onArrive?: () => void,
): CatalogLoad {
  const sources = [KERNEL_SOURCE, ...modules];
  // Least specific first, so specific tags overwrite, whichever file comes in first.
  const chain = [...fallbackChain(language)].reverse();
  const files = chain.map(() => sources.map((): Catalog => ({})));
  const arrived = new Set<string>();
  const done = Promise.all(
    sources.map(async (source, column) => {
      // What the source is waited for: every file, but the kernel not for its English one.
      const awaited = new Set(
        source === KERNEL_SOURCE && chain.length > 1 ? chain.filter((tag) => tag !== "en") : chain,
      );
      await Promise.all(
        chain.map(async (candidate, row) => {
          const texts = await loadFile(source, candidate);
          const cells = files[row];
          if (cells !== undefined) cells[column] = texts;
          awaited.delete(candidate);
          if (awaited.size === 0) arrived.add(source);
          onArrive?.();
        }),
      );
    }),
  ).then(() => undefined);
  const texts = (only?: ReadonlySet<string>): Catalog => {
    const merged: Catalog = {};
    for (const cells of files) {
      sources.forEach((source, column) => {
        if (only === undefined || only.has(source)) Object.assign(merged, cells[column]);
      });
    }
    return merged;
  };
  return { sources, arrived, texts, done };
}

/**
 * Load and merge every catalog for a language, with earlier (more specific) tags of the chain
 * winning. The result maps every known key to its best message; unknown keys stay absent (the
 * caller falls back to the key itself).
 */
export async function loadMessages(
  language: string,
  modules: readonly string[] = registeredModules(),
): Promise<Catalog> {
  const load = startCatalogLoad(language, modules);
  await load.done;
  return load.texts();
}

/** A kernel text for code outside React, in the page's language. */
export async function kernelText(key: string): Promise<string> {
  const messages = await loadMessages(document.documentElement.lang, []);
  return messages[key] ?? englishCatalog[key] ?? key;
}

/** One file's texts. A file that cannot be loaded gives none, so the rest still shows. */
async function loadFile(source: string, language: string): Promise<Catalog> {
  try {
    if (source === KERNEL_SOURCE) return await loadKernelFile(language);
    const catalog = await loadModuleFile(source, language);
    return catalog === null ? {} : namespaced(source, catalog);
  } catch (error) {
    const owner = source === KERNEL_SOURCE ? "kernel" : source;
    console.warn(`[i18n] could not load the ${language} texts of ${owner}`, error);
    return {};
  }
}

async function loadKernelFile(language: string): Promise<Catalog> {
  const entry = Object.entries(kernelLoaders).find(([path]) => pathLanguage(path) === language);
  if (entry === undefined) return {};
  return unwrap(await entry[1]());
}

async function loadModuleFile(module: string, language: string): Promise<Catalog | null> {
  const loaders = moduleLoaders.get(module);
  if (loaders === undefined) return null;
  const entry = Object.entries(loaders).find(([path]) => pathLanguage(path) === language);
  if (entry === undefined) return null;
  return unwrap(await entry[1]());
}

function namespaced(module: string, catalog: Catalog): Catalog {
  const prefix = `${module}.`;
  const out: Catalog = {};
  for (const [key, value] of Object.entries(catalog)) {
    if (key !== "_meta" && key.startsWith(prefix) && typeof value === "string") out[key] = value;
  }
  return out;
}

/** Reset module registrations (tests only). */
export function resetModuleCatalogs(): void {
  setModuleLoaders(new Map());
}
