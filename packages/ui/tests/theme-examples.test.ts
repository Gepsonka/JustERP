import { readFileSync, readdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  resolveTheme,
  themeToCss,
  type ThemeConfig,
  type ThemeOverride,
} from "../src/theme/index.js";

const here = dirname(fileURLToPath(import.meta.url));
const base = JSON.parse(
  readFileSync(resolve(here, "../themes/justerp.theme.json"), "utf8"),
) as ThemeConfig;

const examples = readdirSync(resolve(here, "../themes/examples")).filter((f) =>
  f.endsWith(".theme.json"),
);

describe("committed example theme CSS", () => {
  it("has an example to cover the data-brand path", () => {
    expect(examples).toContain("harbor.theme.json");
  });

  it.each(examples)("%s matches the engine output", (file) => {
    const override = JSON.parse(
      readFileSync(resolve(here, "../themes/examples", file), "utf8"),
    ) as ThemeOverride;
    const cssPath = resolve(here, "../themes/examples", file.replace(/\.theme\.json$/, ".css"));
    expect(readFileSync(cssPath, "utf8")).toBe(themeToCss(resolveTheme(base, override)));
  });
});
