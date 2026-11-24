import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

const here = dirname(fileURLToPath(import.meta.url));
const manifest = readFileSync(join(here, "..", "..", "module.yaml"), "utf8");

/** `path:` entries in `module.yaml` (the shipped sidebar links). */
function manifestPaths(): string[] {
  return [...manifest.matchAll(/^\s*path:\s*(\S+)\s*$/gm)].map((match) => match[1] as string);
}

describe("accounting frontend module", () => {
  it("registers the chart and statement pages under the accounting name", () => {
    expect(definition.name).toBe("accounting");
    expect(definition.routes?.map((route) => route.path)).toEqual([
      "/app/accounting/chart",
      "/app/accounting/trial-balance",
      "/app/accounting/profit-loss",
      "/app/accounting/balance-sheet",
    ]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
    expect(definition.widgets ?? {}).toEqual({});
    expect(Object.keys(definition.slots ?? {})).toEqual(["accounting.FiscalYear.form.footer"]);
  });

  it("ships the page links in the manifest so e2e needs no stubbed paths", () => {
    const paths = manifestPaths();
    for (const route of definition.routes ?? []) {
      expect(paths).toContain(route.path);
    }
  });
});
