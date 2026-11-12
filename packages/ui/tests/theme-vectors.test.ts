import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  checkContrast,
  mergeThemeLayers,
  resolveTheme,
  ThemeError,
  themeToCss,
  type ThemeConfig,
  type ThemeOverride,
} from "../src/theme/index.js";

const here = dirname(fileURLToPath(import.meta.url));
const base = JSON.parse(
  readFileSync(resolve(here, "../themes/justerp.theme.json"), "utf8"),
) as ThemeConfig;
const vectors = JSON.parse(readFileSync(resolve(here, "../themes/vectors.json"), "utf8")) as {
  valid: { id: string; override: ThemeOverride }[];
  invalid: { id: string; override: ThemeOverride; paths: string[] }[];
  contrast: {
    id: string;
    override: ThemeOverride;
    failures: { mode: string; text: string; on: string; min: number }[];
  }[];
  merge: {
    id: string;
    lower: ThemeOverride | null;
    upper: ThemeOverride | null;
    expected: ThemeOverride | null;
  }[];
  css: { id: string; override: ThemeOverride | null; css: string }[];
  injections: string[];
};

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

describe("shared theme conformance vectors", () => {
  for (const vector of vectors.valid) {
    it(`${vector.id} resolves and passes every contrast rule`, () => {
      const resolved = resolveTheme(base, vector.override);
      expect(checkContrast(resolved, base.contrast)).toEqual([]);
      // The resolved theme must compile to CSS without throwing.
      expect(() => themeToCss(resolved)).not.toThrow();
    });
  }

  for (const vector of vectors.invalid) {
    it(`${vector.id} is rejected with every issue at once`, () => {
      try {
        resolveTheme(base, vector.override);
      } catch (error) {
        expect(error).toBeInstanceOf(ThemeError);
        const paths = (error as ThemeError).issues.map((issue) => issue.path).sort();
        expect(paths).toEqual([...vector.paths].sort());
        return;
      }
      expect.unreachable(`${vector.id}: expected ThemeError`);
    });
  }

  for (const vector of vectors.contrast) {
    it(`${vector.id} resolves but fails exactly the listed pairs`, () => {
      const resolved = resolveTheme(base, vector.override);
      const actual = checkContrast(resolved, base.contrast).map((failure) => ({
        mode: failure.mode,
        text: failure.text,
        on: failure.on,
        min: failure.min,
        ratio: round4(failure.ratio),
      }));
      expect(actual).toEqual(
        vector.failures.map((failure) => ({ ...failure, ratio: expect.any(Number) })),
      );
      expect(actual.length).toBe(vector.failures.length);
    });
  }

  for (const vector of vectors.merge) {
    it(`${vector.id} merges exactly like the Python port`, () => {
      expect(mergeThemeLayers(vector.lower, vector.upper)).toEqual(vector.expected);
    });
  }

  for (const vector of vectors.css) {
    it(`${vector.id} compiles to exactly the shared CSS`, () => {
      expect(themeToCss(resolveTheme(base, vector.override ?? undefined))).toBe(vector.css);
    });
  }

  for (const evil of vectors.injections) {
    it(`injection ${JSON.stringify(evil)} is rejected in every token kind`, () => {
      const spots: [string, Partial<ThemeOverride>][] = [
        ["colors.primary.light", { colors: { primary: evil } }],
        ["radius.radius-md", { radius: { "radius-md": evil } }],
        ["shadow.shadow-sm", { shadow: { "shadow-sm": evil } }],
        ["fonts.sans", { fonts: { sans: evil } }],
      ];
      for (const [spot, extra] of spots) {
        try {
          resolveTheme(base, { id: "t", name: "T", extends: "justerp", ...extra });
        } catch (error) {
          expect(error).toBeInstanceOf(ThemeError);
          const paths = (error as ThemeError).issues.map((issue) => issue.path);
          expect(paths.some((path) => path === spot || path.startsWith(`${spot}.`))).toBe(true);
          continue;
        }
        expect.unreachable(`injection ${JSON.stringify(evil)} accepted at ${spot}`);
      }
    });
  }

  it("rejects a theme id that would break out of the CSS selector", () => {
    const resolved = resolveTheme(base, {
      id: "t",
      name: "T",
      extends: "justerp",
      radius: { "radius-md": "12px" },
    });
    expect(() => themeToCss({ ...resolved, id: 'evil"] :root{--x:1} /*' })).toThrow(/theme id/);
  });
});
