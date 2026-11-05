import {
  bestForeground,
  type ContrastFailure,
  type PerMode,
  type ResolvedTheme,
  type ThemeOverride,
} from "@justerp/ui";

/**
 * Draft helpers for the tenant theme editor (issue 109, section 17.6).
 * Kept in a `.ts` module on purpose: the preset values and fallbacks below
 * contain literal hex colors, which the `no-literal-tokens` guard forbids in
 * `.tsx` component sources. Everything here is plain JSON-shaped data and
 * pure functions over the draft override.
 */

/** Elevation presets: None / Soft / Default (= base) / Strong. */
export const SHADOW_PRESETS: {
  label: string;
  values: Record<string, PerMode> | null;
}[] = [
  {
    label: "None",
    values: {
      "shadow-xs": "none",
      "shadow-sm": "none",
      "shadow-md": "none",
      "shadow-lg": "none",
    },
  },
  {
    label: "Soft",
    values: {
      "shadow-xs": { light: "0 1px 1px #00000008", dark: "0 1px 1px #00000033" },
      "shadow-sm": { light: "0 1px 2px #0000000a", dark: "0 1px 3px #0000004d" },
      "shadow-md": { light: "0 2px 4px -2px #0000000d", dark: "0 3px 6px -2px #00000059" },
      "shadow-lg": { light: "0 6px 12px -4px #00000012", dark: "0 8px 16px -4px #00000066" },
    },
  },
  { label: "Default", values: null },
  {
    label: "Strong",
    values: {
      "shadow-xs": { light: "0 1px 2px #00000014", dark: "0 1px 2px #00000099" },
      "shadow-sm": { light: "0 2px 4px #00000024", dark: "0 2px 4px #000000b3" },
      "shadow-md": { light: "0 8px 16px -2px #00000029", dark: "0 8px 16px -2px #000000cc" },
      "shadow-lg": { light: "0 20px 40px -4px #00000033", dark: "0 20px 40px -4px #000000e6" },
    },
  },
];

export function emptyDraft(): ThemeOverride {
  return { id: "custom", name: "Custom theme", extends: "justerp" };
}

/** Seed the draft from the stored override; unknown shapes fall back to empty. */
export function draftFromServer(override: Record<string, unknown> | null): ThemeOverride {
  if (override === null || typeof override !== "object") return emptyDraft();
  return { ...emptyDraft(), ...override } as ThemeOverride;
}

export function perModeOf(value: PerMode | undefined): { light?: string; dark?: string } {
  if (typeof value === "string") return { light: value, dark: value };
  return value ?? {};
}

/** Expand `#rgb` for the native color input, which needs `#rrggbb`. */
export function toColorInput(hex: string): string {
  if (/^#[0-9a-fA-F]{3}$/.test(hex)) {
    const [, r, g, b] = hex;
    return `#${r}${r}${g}${g}${b}${b}`;
  }
  return /^#[0-9a-fA-F]{6}$/.test(hex) ? hex : "#000000";
}

/** Best readable candidate for a failing pair (always meets the minimum). */
export function suggestFix(failure: ContrastFailure, resolved: ResolvedTheme): string {
  const ground = resolved.colors[failure.mode]?.[failure.on] ?? "#ffffff";
  const current = resolved.colors[failure.mode]?.[failure.text] ?? "#000000";
  return bestForeground(ground, [current, "#ffffff", "#000000"]);
}

/** Base-theme elevation token keys, for preset reset in the editor. */
export function baseShadowKeys(theme: { shadow: Record<string, unknown> }): string[] {
  return Object.keys(theme.shadow);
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

/**
 * Layer a company override over the tenant override (issue 109).
 * TypeScript mirror of `erp_core.metadata.theme.merge_theme_overrides`:
 * per-token merges (per mode for colors/shadows), identity falls back
 * to the tenant brand. The editor previews the merged draft so the live
 * preview shows what the company's users will actually see.
 */
export function mergeThemeLayers(
  lower: ThemeLayer | null,
  upper: ThemeLayer | null,
): ThemeOverride | null {
  if (lower === null) return upper === null ? null : { ...(upper as ThemeOverride) };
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
    if (typeof lowSection === "object" && lowSection !== null) Object.assign(section, lowSection);
    if (typeof highSection === "object" && highSection !== null) {
      if (MODE_MERGE_GROUPS.has(group)) {
        for (const [token, value] of Object.entries(highSection)) {
          const baseValue: unknown = section[token];
          if (
            typeof baseValue === "object" &&
            baseValue !== null &&
            typeof value === "object" &&
            value !== null
          ) {
            section[token] = {
              ...(baseValue as Record<string, unknown>),
              ...(value as Record<string, unknown>),
            };
          } else {
            section[token] = value;
          }
        }
      } else {
        Object.assign(section, highSection);
      }
    }
    if (Object.keys(section).length > 0) {
      (merged as Record<string, Record<string, unknown>>)[group] = section;
    }
  }
  return merged as ThemeOverride;
}

/** Replace the elevation tokens with a preset (`null` clears them to base). */
export function applyShadowPreset(
  draft: ThemeOverride,
  values: Record<string, PerMode> | null,
  baseKeys: string[],
): ThemeOverride {
  const shadow = { ...(draft.shadow ?? {}) };
  for (const key of baseKeys) delete shadow[key];
  if (values !== null) Object.assign(shadow, values);
  return { ...draft, shadow };
}

/** Drop one elevation token back to the base theme. */
export function resetShadowToken(draft: ThemeOverride, token: string): ThemeOverride {
  const shadow = { ...(draft.shadow ?? {}) };
  delete shadow[token];
  return { ...draft, shadow };
}
