import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import postcss from "postcss";
import tailwindcss from "tailwindcss";
import { describe, expect, it } from "vitest";
import preset from "../tailwind-preset.js";
import type { ThemeConfig } from "../src/theme/index.js";

const here = dirname(fileURLToPath(import.meta.url));
const base = JSON.parse(
  readFileSync(resolve(here, "../themes/justerp.theme.json"), "utf8"),
) as ThemeConfig;

/** Every `var(--…)` reference inside a preset subtree. */
function referencedVars(node: unknown): string[] {
  if (typeof node === "string")
    return [...node.matchAll(/var\(--([a-z0-9-]+)\)/g)].map((m) => m[1] ?? "");
  if (Array.isArray(node)) return node.flatMap(referencedVars);
  if (node !== null && typeof node === "object") return Object.values(node).flatMap(referencedVars);
  return [];
}

/** Every leaf string inside a preset subtree. */
function leafStrings(node: unknown): string[] {
  if (typeof node === "string") return [node];
  if (Array.isArray(node)) return node.flatMap(leafStrings);
  if (node !== null && typeof node === "object") return Object.values(node).flatMap(leafStrings);
  return [];
}

const extend = preset.theme?.extend as Record<string, unknown>;

describe("tailwind preset token mapping", () => {
  it("covers every color token with its own variable", () => {
    expect(new Set(referencedVars(extend["colors"]))).toEqual(new Set(Object.keys(base.colors)));
  });

  it("covers every radius and shadow token with its own variable", () => {
    expect(new Set(referencedVars(extend["borderRadius"]))).toEqual(
      new Set(Object.keys(base.radius)),
    );
    expect(new Set(referencedVars(extend["boxShadow"]))).toEqual(new Set(Object.keys(base.shadow)));
  });

  it("maps fonts to the font tokens", () => {
    const fonts = extend["fontFamily"] as Record<string, unknown>;
    expect(new Set(referencedVars(fonts))).toEqual(
      new Set(Object.keys(base.fonts).map((key) => `font-${key}`)),
    );
  });

  it("maps the spacing scale to the spacing tokens", () => {
    expect(new Set(referencedVars(extend["spacing"]))).toEqual(new Set(Object.keys(base.spacing)));
  });

  it("spot-checks the shadcn/ui names components use", () => {
    const colors = extend["colors"] as Record<string, unknown>;
    expect(colors["background"]).toBe("var(--background)");
    expect(colors["foreground"]).toBe("var(--foreground)");
    expect(colors["border"]).toBe("var(--border)");
    expect(colors["input"]).toBe("var(--input)");
    expect(colors["ring"]).toBe("var(--ring)");
    const primary = colors["primary"] as Record<string, string>;
    expect(primary["DEFAULT"]).toBe("var(--primary)");
    expect(primary["foreground"]).toBe("var(--primary-foreground)");
    const destructive = colors["destructive"] as Record<string, string>;
    expect(destructive["DEFAULT"]).toBe("var(--destructive)");
    expect(destructive["foreground"]).toBe("var(--destructive-foreground)");
    const sidebar = colors["sidebar"] as Record<string, string>;
    expect(sidebar["DEFAULT"]).toBe("var(--sidebar)");
    expect(sidebar["accent"]).toBe("var(--sidebar-accent)");
    const chart = colors["chart"] as Record<string, string>;
    expect(chart["1"]).toBe("var(--chart-1)");
    expect(chart["6"]).toBe("var(--chart-6)");
    const radii = extend["borderRadius"] as Record<string, string>;
    expect(radii["md"]).toBe("var(--radius-md)");
    const spacing = extend["spacing"] as Record<string, string>;
    expect(spacing["4"]).toBe("var(--space-4)");
    expect(spacing["8"]).toBe("var(--space-8)");
    const shadows = extend["boxShadow"] as Record<string, string>;
    expect(shadows["md"]).toBe("var(--shadow-md)");
  });

  it("contains no literal values, only var(--…) references", () => {
    for (const section of ["colors", "borderRadius", "boxShadow", "fontFamily", "spacing"]) {
      for (const leaf of leafStrings(extend[section])) {
        expect(leaf).not.toMatch(/#[0-9a-fA-F]/);
        expect(leaf).toContain("var(--");
      }
    }
  });

  it("compiles dark: variants on the theme's mode rules, through variables", async () => {
    const css = (
      await postcss([
        tailwindcss({
          presets: [preset],
          content: [
            {
              raw: '<div class="bg-background rounded-md shadow-md dark:bg-primary dark:text-primary-foreground"></div>',
            },
          ],
          corePlugins: { preflight: false },
        }),
      ]).process("@tailwind utilities;", { from: undefined })
    ).css;
    expect(css).toContain("background-color: var(--background)");
    expect(css).toContain("border-radius: var(--radius-md)");
    expect(css).toContain("--tw-shadow: var(--shadow-md)");
    // The OS dark scheme, unless data-theme="light" opts out...
    expect(css).toContain("@media (prefers-color-scheme: dark)");
    expect(css).toContain(':root:not([data-theme="light"])');
    // ...or data-theme="dark" forces dark regardless of the OS.
    expect(css).toContain(':root[data-theme="dark"]');
    expect(css).toContain("background-color: var(--primary)");
    // Utilities never carry their own colors, so dark: and tokens cannot disagree.
    // (`#0000` is Tailwind's own transparent ring fallback, not a token color.)
    expect(css.replaceAll("#0000", "")).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
  });
});
