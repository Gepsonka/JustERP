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
// Font stacks: names, quotes, commas, spaces and hyphens only.
const FONT_STACK = /^[A-Za-z0-9 ,"'_-]{1,200}$/;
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
    for (let depth = 0; ALIAS.test(value); depth++) {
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

/**
 * Merge a user theme over its base and resolve every value.
 * Throws ThemeError listing every invalid value or unknown token, so an editor can show them all at once.
 */
export function resolveTheme(base: ThemeConfig, override?: ThemeOverride): ResolvedTheme {
  const issues: ThemeIssue[] = [];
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
  for (const [name, value] of Object.entries(override?.colors ?? {})) {
    if (!(name in base.colors)) {
      issues.push({ path: `colors.${name}`, message: "unknown color token" });
      continue;
    }
    for (const [mode, v] of Object.entries(perMode(value)) as [Mode, string][]) raw[mode][name] = v;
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
  for (const [name, token] of Object.entries(base.shadow)) {
    const value = perMode(override?.shadow?.[name] ?? {});
    for (const mode of MODES) shadow[mode][name] = value[mode] ?? token[mode];
  }
  for (const name of Object.keys(override?.shadow ?? {})) {
    if (!(name in base.shadow))
      issues.push({ path: `shadow.${name}`, message: "unknown shadow token" });
  }
  for (const mode of MODES) {
    for (const [name, value] of Object.entries(shadow[mode])) {
      if (!SHADOW.test(value))
        issues.push({
          path: `shadow.${name}.${mode}`,
          message: `"${value}" is not a plain box-shadow`,
        });
    }
  }

  const scalars: Record<string, string> = {};
  for (const group of SCALAR_GROUPS) {
    const pattern = group === "opacity" ? NUMBER : LENGTH;
    for (const [name, token] of Object.entries(base[group]))
      scalars[name] = override?.[group]?.[name] ?? token.value;
    for (const name of Object.keys(override?.[group] ?? {})) {
      if (!(name in base[group]))
        issues.push({ path: `${group}.${name}`, message: `unknown ${group} token` });
    }
    for (const name of Object.keys(base[group])) {
      const value = scalars[name] ?? "";
      if (!pattern.test(value))
        issues.push({
          path: `${group}.${name}`,
          message: `"${value}" is not a valid ${group === "opacity" ? "number" : "length"}`,
        });
    }
  }

  const fonts = { ...base.fonts, ...override?.fonts };
  for (const [name, stack] of Object.entries(fonts)) {
    if (!(name in base.fonts))
      issues.push({ path: `fonts.${name}`, message: "unknown font token" });
    else if (!FONT_STACK.test(stack))
      issues.push({
        path: `fonts.${name}`,
        message: "font stack may only hold names, quotes and commas",
      });
  }

  const colors = {
    light: resolveAliases(raw.light, "light", issues),
    dark: resolveAliases(raw.dark, "dark", issues),
  };
  if (issues.length) throw new ThemeError(issues);
  return {
    id: override?.id ?? base.id,
    name: override?.name ?? base.name,
    colors,
    shadow,
    scalars,
    fonts,
  };
}
