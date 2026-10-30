import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const src = resolve(dirname(fileURLToPath(import.meta.url)), "../src");

/**
 * Why only `.tsx`: the theme engine under `src/theme/` must parse hex colors
 * to resolve aliases and check contrast, so it is exempt by design. Component
 * code (`.tsx`) only consumes tokens, through Tailwind token classes or
 * `var(--…)` in CSS. Every pattern below fails the test with the file and
 * line, so a literal never slips in silently.
 */
const HEX_COLOR = /#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8}|[0-9a-fA-F]{3})\b/;
const COLOR_FUNCTION = /\b(?:rgb|hsl)a?\(/i;
const PALETTE_CLASS =
  /(?:^|["'\s])(?:bg|text|border|ring|outline|decoration|divide|placeholder|fill|stroke|accent|caret)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|black|white)-\d+/;
const BARE_MONO_CLASS = /(?:^|["'\s])(?:bg|text|border|ring)-(?:black|white)(?:["'\s]|$)/;

/** `rounded-*` / `shadow-*` suffixes backed by a theme token. */
const TOKEN_ROUNDED = /^rounded(?:-(?:t|r|b|l|tl|tr|bl|br))?-(?:none|xs|sm|md|lg|xl|full)$/;
const TOKEN_SHADOW = /^shadow-(?:none|xs|sm|md|lg)$/;
const VAR_ARBITRARY = /\[.*var\(--/;

function componentFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) return componentFiles(path);
    return path.endsWith(".tsx") && !path.endsWith(".test.tsx") ? [path] : [];
  });
}

function checkFile(path: string): string[] {
  const violations: string[] = [];
  const lines = readFileSync(path, "utf8").split("\n");
  lines.forEach((line, index) => {
    const where = `${path}:${index + 1}`;
    if (HEX_COLOR.test(line)) violations.push(`${where}: literal hex color: ${line.trim()}`);
    if (COLOR_FUNCTION.test(line))
      violations.push(`${where}: color function, use a token: ${line.trim()}`);
    if (PALETTE_CLASS.test(line))
      violations.push(`${where}: Tailwind palette class, use a token class: ${line.trim()}`);
    if (BARE_MONO_CLASS.test(line))
      violations.push(`${where}: literal black/white class, use a token class: ${line.trim()}`);
    for (const token of line.match(/\b(?:rounded|shadow)(?:-[a-z0-9-[\]]+)*/g) ?? []) {
      if (token.startsWith("rounded")) {
        if (!TOKEN_ROUNDED.test(token) && !VAR_ARBITRARY.test(token))
          violations.push(`${where}: radius without a token: ${token}`);
        if (token === "rounded") violations.push(`${where}: bare rounded is not a token: ${token}`);
      } else if (!TOKEN_SHADOW.test(token) && !VAR_ARBITRARY.test(token)) {
        violations.push(`${where}: shadow without a token: ${token}`);
      }
    }
  });
  return violations;
}

describe("no literal colors or radii in components", () => {
  it("scans every component for hex, palette classes and non-token radii", () => {
    const files = componentFiles(src);
    expect(files.length).toBeGreaterThan(0);
    expect(files.flatMap(checkFile)).toEqual([]);
  });
});
