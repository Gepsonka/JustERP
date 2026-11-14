/**
 * Apps catalog types and pure filter helpers (`ARCHITECTURE.md` §9.7,
 * issue #84). Shapes mirror `GET /api/v1/modules` /
 * `GET /api/v1/modules/{name}` / `POST .../enable` / `POST .../disable`
 * (`apps/api/src/erp_api/modules.py`) plus the platform-only
 * install/upgrade/uninstall job endpoints
 * (`apps/api/src/erp_api/platform.py`); the API stays the authority and
 * the UI never invents operations outside these contracts.
 */

/** One `uses` entry with no provider in the build (read-only, §9.12). */
export interface UnmetUse {
  feature: string;
  fallback: string;
  providers: string[];
}

/** One declared feature dependency with its fallback contract. */
export interface ModuleFeatureUse {
  feature: string;
  fallback: string;
  reason: string | null;
}

/** One catalog row: manifest display fields plus per-tenant state. */
export interface ModuleSummary {
  name: string;
  title: string;
  application: boolean;
  category: string | null;
  summary: string | null;
  icon: string | null;
  installed: boolean;
  enabled: boolean;
  dependents: string[];
  unmet_uses: UnmetUse[];
}

/** One entity a module provides: its key plus the display label. */
export interface ProvidedEntity {
  key: string;
  label: string;
}

/** Full detail: everything in the summary plus manifest metadata. */
export interface ModuleDetail extends ModuleSummary {
  description: string | null;
  author: string | null;
  website: string | null;
  version: string;
  depends: string[];
  auto_install: boolean | string[];
  demo: string[];
  provides_entities: ProvidedEntity[];
  provides_roles: string[];
  provides_features: string[];
  uses: ModuleFeatureUse[];
}

/** Result of `POST /api/v1/modules/{name}/enable` (preview or apply). */
export interface EnableResult {
  requested: string;
  to_enable: string[];
  already_enabled: string[];
  applied: boolean;
}

/** Result of `POST /api/v1/modules/{name}/disable` (preview or apply). */
export interface DisableResult {
  target: string;
  to_disable: string[];
  unaffected: string[];
  applied: boolean;
}

/**
 * Preview of a database-level install/upgrade (`ModulePlanOut`): the
 * dependency-ordered `to_install` set plus pending migration counts.
 * `applied` is always false — previews run nothing.
 */
export interface ModulePlan {
  module: string;
  to_install: string[];
  already_installed: string[];
  pending_migrations: Record<string, number>;
  applied: boolean;
}

/**
 * Preview of a database-level uninstall (`UninstallPreviewOut`): the
 * installed dependents that block the uninstall plus the tenants that
 * still have the module enabled. `applied` is always false.
 */
export interface UninstallPreview {
  module: string;
  dependents: string[];
  enabled_tenants: string[];
  enabled_tenants_count: number;
  requires_confirm: string;
  applied: boolean;
}

/**
 * One platform module job (`JobOut`). `state` is `queued` / `running`
 * while work is in flight and `succeeded` / `failed` once terminal.
 */
export interface PlatformJob {
  id: string;
  operation: string;
  module: string;
  state: string;
  progress: Record<string, unknown>;
  log: string;
  error: string | null;
  requested_by: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

/** A platform job still needs polling (`queued` or `running`). */
export function isPlatformJobActive(job: Pick<PlatformJob, "state">): boolean {
  return job.state === "queued" || job.state === "running";
}

/** A platform job finished successfully. */
export function isPlatformJobSucceeded(job: Pick<PlatformJob, "state">): boolean {
  return job.state === "succeeded";
}

/** Label for modules without a manifest category. */
export const UNCATEGORIZED = "Uncategorized";

/** Normalized category: manifest `null` reads as `Uncategorized`. */
export function moduleCategory(module: Pick<ModuleSummary, "category">): string {
  return module.category ?? UNCATEGORIZED;
}

/** Sorted unique categories across the catalog (never empty input-safe). */
export function moduleCategories(modules: readonly ModuleSummary[]): string[] {
  return [...new Set(modules.map(moduleCategory))].sort((a, b) => a.localeCompare(b));
}

/** Human-readable per-tenant state for badges and screen readers. */
export function moduleStateLabel(module: Pick<ModuleSummary, "installed" | "enabled">): string {
  if (!module.installed) return "Not installed";
  return module.enabled ? "Enabled" : "Disabled";
}

/** Enable is offered only for installed-but-disabled modules. */
export function canEnable(module: Pick<ModuleSummary, "installed" | "enabled">): boolean {
  return module.installed && !module.enabled;
}

/** Disable is offered only for enabled modules. */
export function canDisable(module: Pick<ModuleSummary, "installed" | "enabled">): boolean {
  return module.installed && module.enabled;
}

export interface ModuleFilter {
  /** Case-insensitive substring over name, title and summary. */
  query?: string;
  /** Exact category, or `null`/omitted for all categories. */
  category?: string | null;
  /** When true, keep only `application: true` rows (apps, not bridges). */
  appsOnly?: boolean;
}

/**
 * Pure catalog filter for the Apps page search, category select and
 * "apps only" toggle. Case-insensitive; blank queries match everything.
 */
export function filterModules(
  modules: readonly ModuleSummary[],
  filter: ModuleFilter = {},
): ModuleSummary[] {
  const query = (filter.query ?? "").trim().toLowerCase();
  return modules.filter((module) => {
    if (filter.appsOnly === true && !module.application) return false;
    if (filter.category !== undefined && filter.category !== null) {
      if (moduleCategory(module) !== filter.category) return false;
    }
    if (query.length > 0) {
      const haystack = `${module.name} ${module.title} ${module.summary ?? ""}`.toLowerCase();
      if (!haystack.includes(query)) return false;
    }
    return true;
  });
}
