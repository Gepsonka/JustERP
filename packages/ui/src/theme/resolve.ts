import { bestForeground, isHexColor } from "./contrast.js";
import {
  MODES,
  ThemeError,
  type Mode,
  type PerMode,
  type ResolvedTheme,
  type ThemeConfig,
  type ThemeIssue,
  type ThemeOverride,
} from "./types.js";

const ALIAS = /^\{([A-Za-z0-9][A-Za-z0-9_.-]*)\}$/;
const LENGTH = /^(?:0|\d+(?:\.\d+)?(?:px|rem|em|%))$/;
const NUMBER = /^\d+(?:\.\d+)?$/;
// Shadows: lengths, hex colors and commas only; no var(), url() or other functions.
const SHADOW =
  /^(?:none|(?:inset\s+)?(?:-?\d+(?:\.\d+)?(?:px)?\s+){2,4}#[0-9a-f]{3,8}(?:\s*,\s*(?:inset\s+)?(?:-?\d+(?:\.\d+)?(?:px)?\s+){2,4}#[0-9a-f]{3,8})*)$/i;
// Font stacks: names, quotes, commas, spaces and hyphens only. Quotes
// must pair up: a stray `"` would leave a broken `font-family` behind.
const FONT_STACK = /^[A-Za-z0-9 ,"'_-]{1,200}$/;
// `$` in JavaScript matches before a trailing newline, so every grammar
// additionally rejects carriage returns and newlines (`fullmatch`).
const NO_NEWLINE = /[\r\n]/;
const ID = /^[a-z0-9][a-z0-9-]{0,62}$/;

function full(pattern: RegExp, value: string): boolean {
  return !NO_NEWLINE.test(value) && pattern.test(value);
}

/** Every top-level key a theme override may carry; anything else is rejected. */
const THEME_KEYS = new Set([
  "id",
  "name",
  "description",
  "extends",
  "colors",
  "radius",
  "borderWidth",
  "shadow",
  "spacing",
  "opacity",
  "fonts",
]);

/** Identity size caps: a 5 MB name is echoed to every user at boot. */
const MAX_NAME_LENGTH = 200;
const MAX_DESCRIPTION_LENGTH = 2000;
const SCALAR_GROUPS = ["radius", "borderWidth", "spacing", "opacity"] as const;
const MAX_ALIAS_DEPTH = 8;

function perMode(value: PerMode): Partial<Record<Mode, string>> {
  return typeof value === "string" ? { light: value, dark: value } : value;
}

function resolveAliases(
  colors: Record<string, string>,
  mode: Mode,
  issues: ThemeIssue[],
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of Object.keys(colors)) {
    let value = colors[name] ?? "";
    for (let depth = 0; full(ALIAS, value); depth++) {
      const target = ALIAS.exec(value)?.[1] ?? "";
      const next = colors[target];
      if (next === undefined || depth >= MAX_ALIAS_DEPTH) {
        issues.push({
          path: `colors.${name}.${mode}`,
          message: `alias {${target}} does not resolve`,
        });
        value = "";
        break;
      }
      value = next;
    }
    if (value && !isHexColor(value)) {
      issues.push({
        path: `colors.${name}.${mode}`,
        message: `"${value}" is not a hex color (#rgb or #rrggbb)`,
      });
    }
    out[name] = value;
  }
  return out;
}

function mappingSection(
  override: Record<string, unknown> | undefined,
  group: string,
  issues: ThemeIssue[],
): Record<string, unknown> {
  const section = override?.[group];
  if (section === undefined || section === null) return {};
  if (typeof section !== "object" || Array.isArray(section)) {
    issues.push({ path: group, message: `"${group}" must be an object of tokens` });
    return {};
  }
  return section as Record<string, unknown>;
}

/**
 * Merge a user theme over its base and resolve every value.
 * Throws ThemeError listing every invalid value or unknown token, so an editor can show them all at once.
 * Mirrors `resolve_theme` in `packages/erp-core/src/erp_core/metadata/theme.py`.
 */
export function resolveTheme(base: ThemeConfig, override?: ThemeOverride): ResolvedTheme {
  const issues: ThemeIssue[] = [];
  const layer = (override ?? {}) as unknown as Record<string, unknown>;
  for (const key of Object.keys(layer)) {
    // `$schema` is file metadata (the JSON schema pointer in committed
    // theme files), not a token: both engines ignore it.
    if (key === "$schema") continue;
    if (!THEME_KEYS.has(key)) issues.push({ path: key, message: `unknown theme key "${key}"` });
  }
  const rawId = layer.id;
  const id = typeof rawId === "string" && full(ID, rawId) ? rawId : base.id;
  if (rawId !== undefined && rawId !== null && id === base.id && rawId !== base.id)
    issues.push({
      path: "id",
      message: "id must be 1-63 lowercase letters, digits and hyphens",
    });
  const rawName = layer.name;
  const name =
    typeof rawName === "string" && rawName.length >= 1 && rawName.length <= MAX_NAME_LENGTH
      ? rawName
      : base.name;
  if (rawName !== undefined && rawName !== null && name === base.name && rawName !== base.name)
    issues.push({
      path: "name",
      message: `name must be 1-${MAX_NAME_LENGTH} characters of text`,
    });
  const rawDescription = layer.description;
  if (
    rawDescription !== undefined &&
    rawDescription !== null &&
    (typeof rawDescription !== "string" || rawDescription.length > MAX_DESCRIPTION_LENGTH)
  )
    issues.push({
      path: "description",
      message: `description must be at most ${MAX_DESCRIPTION_LENGTH} characters`,
    });
  if (override && override.extends !== base.id) {
    issues.push({
      path: "extends",
      message: `extends "${override.extends}", expected "${base.id}"`,
    });
  }

  const raw: Record<Mode, Record<string, string>> = { light: {}, dark: {} };
  for (const [name, token] of Object.entries(base.colors)) {
    raw.light[name] = token.light;
    raw.dark[name] = token.dark;
  }
  for (const [name, value] of Object.entries(mappingSection(layer, "colors", issues))) {
    if (!(name in base.colors)) {
      issues.push({ path: `colors.${name}`, message: "unknown color token" });
      continue;
    }
    if (value === null || value === undefined) continue; // explicit null means absent
    for (const [mode, v] of Object.entries(perMode(value as PerMode)) as [Mode, unknown][]) {
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      if (mode !== "light" && mode !== "dark") continue;
      if (typeof v === "string") raw[mode][name] = v;
      else
        issues.push({
          path: `colors.${name}.${mode}`,
          message: `"${String(v)}" is not a hex color (#rgb or #rrggbb)`,
        });
    }
    // A recolored fill keeps readable text: pick the better of the base's two candidates unless the user set it.
    const fg = `${name}-foreground`;
    if (fg in base.colors && !(fg in (override?.colors ?? {}))) {
      for (const mode of MODES) {
        const ground = raw[mode][name] ?? "";
        if (isHexColor(ground))
          raw[mode][fg] = bestForeground(ground, [
            "#ffffff",
            base.colors.foreground?.light ?? "#000000",
          ]);
      }
    }
  }

  const shadow: Record<Mode, Record<string, string>> = { light: {}, dark: {} };
  const overrideShadow = mappingSection(layer, "shadow", issues);
  for (const [name, token] of Object.entries(base.shadow)) {
    const leaf = (overrideShadow[name] ?? {}) as PerMode | Record<Mode, string>;
    const value = perMode(typeof leaf === "string" || typeof leaf === "object" ? leaf : {});
    for (const mode of MODES) {
      const candidate = value[mode] ?? token[mode];
      shadow[mode][name] = typeof candidate === "string" ? candidate : String(candidate);
    }
  }
  for (const name of Object.keys(overrideShadow)) {
    if (!(name in base.shadow))
      issues.push({ path: `shadow.${name}`, message: "unknown shadow token" });
  }
  for (const mode of MODES) {
    for (const [name, value] of Object.entries(shadow[mode])) {
      if (!full(SHADOW, value))
        issues.push({
          path: `shadow.${name}.${mode}`,
          message: `"${value}" is not a plain box-shadow`,
        });
    }
  }

  const scalars: Record<string, string> = {};
  for (const group of SCALAR_GROUPS) {
    const pattern = group === "opacity" ? NUMBER : LENGTH;
    const groupOverride = mappingSection(layer, group, issues);
    for (const [name, token] of Object.entries(base[group])) {
      const leaf = (groupOverride[name] ?? token.value) as unknown;
      // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
      scalars[name] = typeof leaf === "string" ? leaf : String(leaf === null ? token.value : leaf);
    }
    for (const name of Object.keys(groupOverride)) {
      if (!(name in base[group]))
        issues.push({ path: `${group}.${name}`, message: `unknown ${group} token` });
    }
    for (const name of Object.keys(base[group])) {
      const value = scalars[name] ?? "";
      if (!full(pattern, value))
        issues.push({
          path: `${group}.${name}`,
          message: `"${value}" is not a valid ${group === "opacity" ? "number" : "length"}`,
        });
    }
  }

  const overrideFonts = mappingSection(layer, "fonts", issues);
  const fonts: Record<string, string> = { ...base.fonts };
  for (const [name, stack] of Object.entries(overrideFonts)) {
    if (stack === null || stack === undefined) continue; // explicit null means absent
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    fonts[name] = typeof stack === "string" ? stack : String(stack);
  }
  for (const [name, stack] of Object.entries(fonts)) {
    if (!(name in base.fonts))
      issues.push({ path: `fonts.${name}`, message: "unknown font token" });
    else if (!full(FONT_STACK, stack))
      issues.push({
        path: `fonts.${name}`,
        message: "font stack may only hold names, quotes and commas",
      });
    else if (
      (stack.match(/"/g) ?? []).length % 2 !== 0 ||
      (stack.match(/'/g) ?? []).length % 2 !== 0
    )
      issues.push({
        path: `fonts.${name}`,
        message: "font stack quotes must pair up",
      });
  }

  const colors = {
    light: resolveAliases(raw.light, "light", issues),
    dark: resolveAliases(raw.dark, "dark", issues),
  };
  if (issues.length) throw new ThemeError(issues);
  return {
    id,
    name,
    colors,
    shadow,
    scalars,
    fonts,
  };
}
