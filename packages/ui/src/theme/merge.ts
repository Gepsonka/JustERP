import type { ThemeOverride } from "./types.js";

/** Token groups that vary per light/dark mode (mirrors the API merge). */
const MODE_MERGE_GROUPS: ReadonlySet<string> = new Set(["colors", "shadow"]);

/**
 * JSON shape of a theme override layer, full or partial (issue 109).
 * A structural interface — unlike `ThemeOverride` it carries no
 * required fields, so both stored layers and editor drafts fit, and
 * unlike `Record<string, unknown>` it needs no casts (interfaces have
 * no implicit index signature).
 */
export interface ThemeLayer {
  id?: unknown;
  name?: unknown;
  description?: unknown;
  extends?: unknown;
  colors?: unknown;
  radius?: unknown;
  borderWidth?: unknown;
  shadow?: unknown;
  spacing?: unknown;
  opacity?: unknown;
  fonts?: unknown;
}

const MERGE_GROUPS = [
  "colors",
  "radius",
  "borderWidth",
  "shadow",
  "spacing",
  "opacity",
  "fonts",
] as const;

/**
 * Layer a company override over the tenant override (issue 109).
 * TypeScript mirror of `erp_core.metadata.theme.merge_theme_overrides`:
 * per-token merges (per mode for colors/shadows), identity falls back
 * to the tenant brand, explicit nulls count as absent. Shared merge
 * vectors in `packages/ui/themes/vectors.json` pin both engines.
 */
export function mergeThemeLayers(
  lower: ThemeLayer | Record<string, unknown> | null,
  upper: ThemeLayer | Record<string, unknown> | null,
): ThemeOverride | null {
  // A lone layer still normalizes (nulls dropped) through the merge path.
  if (lower === null) return upper === null ? null : mergeThemeLayers({}, upper);
  if (upper === null) return { ...(lower as ThemeOverride) };
  const merged: ThemeLayer = {};
  for (const key of ["id", "name", "description", "extends"] as const) {
    const value = upper[key] ?? lower[key];
    if (value !== undefined && value !== null) merged[key] = value;
  }
  for (const group of MERGE_GROUPS) {
    const lowSection: unknown = lower[group];
    const highSection: unknown = upper[group];
    if (typeof lowSection !== "object" || lowSection === null) {
      if (typeof highSection !== "object" || highSection === null) continue;
    }
    const section: Record<string, unknown> = {};
    if (typeof lowSection === "object" && lowSection !== null && !Array.isArray(lowSection)) {
      for (const [token, value] of Object.entries(lowSection)) {
        // Explicit nulls count as absent (a cleared token falls back).
        if (value !== undefined && value !== null) section[token] = value;
      }
    }
    if (typeof highSection === "object" && highSection !== null && !Array.isArray(highSection)) {
      if (MODE_MERGE_GROUPS.has(group)) {
        for (const [token, value] of Object.entries(highSection)) {
          if (value === undefined || value === null) continue;
          const baseValue: unknown = section[token];
          if (
            typeof baseValue === "object" &&
            baseValue !== null &&
            !Array.isArray(baseValue) &&
            typeof value === "object" &&
            value !== null &&
            !Array.isArray(value)
          ) {
            const combined: Record<string, unknown> = {};
            for (const source of [baseValue, value]) {
              for (const [mode, shade] of Object.entries(source as Record<string, unknown>)) {
                if (shade !== undefined && shade !== null) combined[mode] = shade;
              }
            }
            section[token] = combined;
          } else {
            section[token] = value;
          }
        }
      } else {
        for (const [token, value] of Object.entries(highSection)) {
          if (value !== undefined && value !== null) section[token] = value;
        }
      }
    }
    if (Object.keys(section).length > 0) {
      (merged as Record<string, Record<string, unknown>>)[group] = section;
    }
  }
  return merged as ThemeOverride;
}
