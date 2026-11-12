import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  checkContrast,
  contrastRatio,
  resolveTheme,
  ThemeError,
  themeToCss,
  type ThemeConfig,
  type ThemeOverride,
} from "../src/theme/index.js";

const read = (p: string) => JSON.parse(readFileSync(resolve(__dirname, "..", p), "utf8"));
const base = read("themes/justerp.theme.json") as ThemeConfig;
const harbor = read("themes/examples/harbor.theme.json") as ThemeOverride;
const override = (o: Partial<ThemeOverride>): ThemeOverride => ({
  id: "t",
  name: "T",
  extends: "justerp",
  ...o,
});

describe("contrastRatio", () => {
  it("matches WCAG reference values", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#fff", "#fff")).toBe(1);
    expect(contrastRatio("#767676", "#ffffff")).toBeCloseTo(4.54, 2);
  });
});

describe("default theme", () => {
  const theme = resolveTheme(base);

  it("passes every contrast rule in both modes", () => {
    expect(checkContrast(theme, base.contrast)).toEqual([]);
  });

  // Issue #178: chart series marks must stay distinguishable from the
  // card surface in both modes (marks carry labels too, never colour
  // alone — this ratio is the floor, not the encoding).
  it.each([1, 2, 3, 4, 5, 6])("chart-%i meets 3:1 on card in both modes", (series) => {
    for (const mode of ["light", "dark"] as const) {
      // Chart and card tokens are required theme keys; the cast only
      // satisfies `noUncheckedIndexedAccess` for the record lookup.
      const mark = theme.colors[mode][`chart-${series}`] as string;
      const card = theme.colors[mode].card as string;
      expect(
        contrastRatio(mark, card),
        `chart-${series} on card (${mode}): ${mark} vs ${card}`,
      ).toBeGreaterThanOrEqual(3);
    }
  });

  it("resolves aliases to hex values", () => {
    expect(theme.colors.light.ring).toBe(base.colors.primary?.light);
    expect(theme.colors.dark["card-foreground"]).toBe(base.colors.foreground?.dark);
  });

  it("matches the committed theme.css", () => {
    const committed = readFileSync(resolve(__dirname, "../src/styles/theme.css"), "utf8");
    expect(themeToCss(theme, { isDefault: true })).toBe(committed);
  });
});

describe("user themes", () => {
  it("override only what they list and stay readable", () => {
    const theme = resolveTheme(base, harbor);
    expect(theme.colors.light.primary).toBe("#1d4f91");
    expect(theme.colors.light.card).toBe(base.colors.card?.light);
    expect(theme.scalars["radius-md"]).toBe("8px");
    expect(theme.colors.dark.sidebar).toBe(base.colors.sidebar?.dark);
    expect(checkContrast(theme, base.contrast)).toEqual([]);
  });

  it("follow a recolored primary through aliases", () => {
    expect(resolveTheme(base, harbor).colors.light.ring).toBe("#1d4f91");
  });

  it("pick a readable foreground for a recolored fill", () => {
    const light = resolveTheme(base, override({ colors: { primary: "#f2d64b" } }));
    expect(light.colors.light["primary-foreground"]).toBe(base.colors.foreground?.light);
    const dark = resolveTheme(base, override({ colors: { primary: "#4a1d6e" } }));
    expect(dark.colors.light["primary-foreground"]).toBe("#ffffff");
  });

  it("report contrast failures", () => {
    const theme = resolveTheme(base, override({ colors: { "muted-foreground": "#cccccc" } }));
    const failures = checkContrast(theme, base.contrast);
    expect(failures.some((f) => f.text === "muted-foreground" && f.mode === "light")).toBe(true);
  });

  it("reject unknown tokens and unsafe values, listing every issue", () => {
    const bad = override({
      colors: { primary: "red", nope: "#fff" },
      radius: { "radius-md": "calc(1px)" },
      shadow: { "shadow-sm": "0 0 0 url(x)" },
      fonts: { sans: "x; } body { display: none" },
    });
    try {
      resolveTheme(base, bad);
      expect.unreachable();
    } catch (e) {
      expect(e).toBeInstanceOf(ThemeError);
      const paths = (e as ThemeError).issues.map((i) => i.path);
      expect(paths).toEqual(
        expect.arrayContaining([
          "colors.primary.light",
          "colors.nope",
          "radius.radius-md",
          "shadow.shadow-sm.light",
          "fonts.sans",
        ]),
      );
    }
  });

  it("reject broken aliases and a wrong base", () => {
    expect(() => resolveTheme(base, override({ colors: { primary: "{missing}" } }))).toThrow(
      ThemeError,
    );
    expect(() => resolveTheme(base, override({ extends: "other" }))).toThrow(/extends/);
  });
});

describe("themeToCss", () => {
  it("scopes user themes to data-brand and writes both modes in full", () => {
    const css = themeToCss(resolveTheme(base, harbor));
    expect(css).toContain(':root[data-brand="harbor"] {');
    expect(css).toContain(':root[data-brand="harbor"]:not([data-theme="light"])');
    expect(css).toContain(':root[data-brand="harbor"][data-theme="dark"]');
    expect(css).toContain("--primary: #1d4f91;");
    expect(css).toContain("--radius-md: 8px;");
  });

  it("refuses ids that would break the selector", () => {
    const theme = { ...resolveTheme(base), id: 'x"] , body { color: red } [a="' };
    expect(() => themeToCss(theme)).toThrow(/theme id/);
  });

  it("never throws a bare error on hostile mutations", () => {
    // Seeded fuzz (issue 109): hostile values at every token position
    // must throw ThemeError (all issues at once) or resolve — never a
    // TypeError/RangeError from deep in the resolver.
    let seed = 109;
    const random = (): number => {
      seed = (seed * 1103515245 + 12345) % 2147483648;
      return seed / 2147483648;
    };
    const evils = [
      "#fff\n",
      "acme\n",
      "8px\n",
      "none\n",
      'Arial"',
      "url(x)",
      ";",
      "{",
      "}",
      ":root{--x:1}",
      "</style>",
      "\0",
      "A".repeat(10000),
      "#",
      "#gggggg",
      "expression(alert(1))",
      123,
      null,
      ["#ffffff"],
      { light: 1 },
    ];
    const pick = <T,>(items: T[]): T => items[Math.floor(random() * items.length)] as T;
    const tokens: [string, string][] = [
      ["colors", "primary"],
      ["radius", "radius-md"],
      ["shadow", "shadow-sm"],
      ["fonts", "sans"],
      ["spacing", "space-2"],
      ["opacity", "opacity-disabled"],
      ["borderWidth", "border-width"],
    ];
    for (let round = 0; round < 300; round++) {
      const payload: Record<string, unknown> = { id: "t", name: "T", extends: "justerp" };
      const count = 1 + Math.floor(random() * 4);
      for (let i = 0; i < count; i++) {
        const [group, token] = pick(tokens);
        const section = (payload[group] ?? {}) as Record<string, unknown>;
        section[token] = pick(evils);
        payload[group] = section;
      }
      try {
        resolveTheme(base, payload as unknown as ThemeOverride);
      } catch (error) {
        expect(error).toBeInstanceOf(ThemeError);
        expect((error as ThemeError).issues.length).toBeGreaterThan(0);
      }
    }
  });
});
