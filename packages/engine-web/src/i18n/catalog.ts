/**
 * Catalog loading and lookup (issue 254 §2): one ICU MessageFormat JSON
 * per language, lazy-loaded per language so the initial bundle stays
 * small. Kernel catalogs ship with `@justerp/engine` (same files the
 * Python side reads as package data); module catalogs register through
 * the module definition and load only when the module is in the build.
 * A module catalog can never override a kernel string: kernel keys win,
 * always. Translation itself is synchronous over preloaded messages (see
 * `provider.tsx`); this module owns loading and merging.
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

/** Module catalog loaders registered by frontend modules. */
const moduleLoaders = new Map<string, Record<string, CatalogLoader>>();

/**
 * Register a module's catalog loaders (called from the module's
 * `index.ts`, e.g. `registerModuleCatalogs("crm", import.meta.glob(...))`).
 * Only `<module>.`-namespaced keys are ever read from them.
 */
export function registerModuleCatalogs(
  module: string,
  loaders: Record<string, CatalogLoader>,
): void {
  moduleLoaders.set(module, loaders);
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

/**
 * Load and merge every catalog for a language: per chain tag
 * (`pt-BR` → `pt` → `en`) the module files, then the kernel file, with
 * earlier (more specific) tags winning. The result maps every known key
 * to its best message; unknown keys stay absent (the caller falls back
 * to the key itself).
 */
export async function loadMessages(
  language: string,
  modules?: readonly string[],
): Promise<Catalog> {
  const merged: Catalog = {};
  // Least specific first, so specific tags overwrite.
  for (const candidate of [...fallbackChain(language)].reverse()) {
    Object.assign(merged, await loadKernelFile(candidate));
    for (const module of modules ?? registeredModules()) {
      const catalog = await loadModuleFile(module, candidate);
      if (catalog !== null) Object.assign(merged, namespaced(module, catalog));
    }
  }
  return merged;
}

/** A kernel text for code outside React, in the page's language. */
export async function kernelText(key: string): Promise<string> {
  // A failed download must not hide what the text is about.
  const messages = await loadMessages(document.documentElement.lang, []).catch((): Catalog => ({}));
  return messages[key] ?? englishCatalog[key] ?? key;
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
  moduleLoaders.clear();
}
