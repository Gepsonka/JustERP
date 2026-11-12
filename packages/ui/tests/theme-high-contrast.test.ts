import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  checkContrast,
  contrastRatio,
  resolveTheme,
  type ThemeConfig,
  type ThemeOverride,
} from "../src/theme/index.js";

const here = dirname(fileURLToPath(import.meta.url));

/**
 * Built-in high-contrast override (issue 109): every text pair the base
 * config checks at 4.5:1 reads at 7:1 or better in both modes. Control
 * borders, focus ring and chart marks keep their 3:1 rules — the override
 * only strengthens text.
 */
describe("high-contrast example", () => {
  const base = JSON.parse(
    readFileSync(resolve(here, "../themes/justerp.theme.json"), "utf8"),
  ) as ThemeConfig;
  const override = JSON.parse(
    readFileSync(resolve(here, "../themes/examples/high-contrast.theme.json"), "utf8"),
  ) as ThemeOverride;

  it("extends the built-in theme under its own brand", () => {
    expect(override.extends).toBe("justerp");
    expect(override.id).toBe("high-contrast");
  });

  it("reads every text pair at 7:1 or better", () => {
    const resolved = resolveTheme(base, override);
    expect(checkContrast(resolved, base.contrast)).toEqual([]);
    for (const rule of base.contrast) {
      if (rule.min < 4.5) continue;
      for (const mode of ["light", "dark"] as const) {
        for (const on of rule.on) {
          const ratio = contrastRatio(
            resolved.colors[mode][rule.text] ?? "#000000",
            resolved.colors[mode][on] ?? "#ffffff",
          );
          expect(ratio).toBeGreaterThanOrEqual(7);
        }
      }
    }
  });
});
