import {
  bestForeground,
  mergeThemeLayers,
  type ContrastFailure,
  type PerMode,
  type ResolvedTheme,
  type ThemeLayer,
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
  labelKey: string;
  values: Record<string, PerMode> | null;
}[] = [
  {
    labelKey: "theme.shadow_none",
    values: {
      "shadow-xs": "none",
      "shadow-sm": "none",
      "shadow-md": "none",
      "shadow-lg": "none",
    },
  },
  {
    labelKey: "theme.shadow_soft",
    values: {
      "shadow-xs": { light: "0 1px 1px #00000008", dark: "0 1px 1px #00000033" },
      "shadow-sm": { light: "0 1px 2px #0000000a", dark: "0 1px 3px #0000004d" },
      "shadow-md": { light: "0 2px 4px -2px #0000000d", dark: "0 3px 6px -2px #00000059" },
      "shadow-lg": { light: "0 6px 12px -4px #00000012", dark: "0 8px 16px -4px #00000066" },
    },
  },
  { labelKey: "theme.shadow_default", values: null },
  {
    labelKey: "theme.shadow_strong",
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

/** Identity-free layer for a company without overrides yet (issue 109). */
export function emptyLayerDraft(): ThemeOverride {
  // `{ extends }` alone merges to the tenant brand, and saving it clears
  // the company row instead of storing an empty layer.
  const layer = mergeThemeLayers({}, { extends: "justerp" });
  return layer ?? emptyDraft();
}

/** Canonical draft JSON for dirty-checking (key order independent). */
export function draftFingerprint(draft: ThemeLayer | null): string | null {
  if (draft === null) return null;
  const stable = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(stable);
    if (typeof value === "object" && value !== null) {
      return Object.fromEntries(
        Object.keys(value as Record<string, unknown>)
          .sort()
          .map((key) => [key, stable((value as Record<string, unknown>)[key])]),
      );
    }
    return value;
  };
  return JSON.stringify(stable(draft));
}

/** Seed the draft from the stored override; unknown shapes fall back to empty. */
export function draftFromServer(override: Record<string, unknown> | null): ThemeOverride {
  if (override === null || typeof override !== "object") return emptyDraft();
  return { ...emptyDraft(), ...override };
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
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const ground = resolved.colors[failure.mode]?.[failure.on] ?? "#ffffff";
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const current = resolved.colors[failure.mode]?.[failure.text] ?? "#000000";
  return bestForeground(ground, [current, "#ffffff", "#000000"]);
}

/** Base-theme elevation token keys, for preset reset in the editor. */
export function baseShadowKeys(theme: { shadow: Record<string, unknown> }): string[] {
  return Object.keys(theme.shadow);
}

/** Replace the elevation tokens with a preset (`null` clears them to base). */
export function applyShadowPreset(
  draft: ThemeOverride,
  values: Record<string, PerMode> | null,
  baseKeys: string[],
): ThemeOverride {
  const shadow = { ...(draft.shadow ?? {}) };
  // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
  for (const key of baseKeys) delete shadow[key];
  if (values !== null) Object.assign(shadow, values);
  return { ...draft, shadow };
}

/** Drop one elevation token back to the base theme. */
export function resetShadowToken(draft: ThemeOverride, token: string): ThemeOverride {
  const shadow = { ...(draft.shadow ?? {}) };
  // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
  delete shadow[token];
  return { ...draft, shadow };
}
