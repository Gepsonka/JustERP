import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  importMapIsCurrent,
  renderVersionsModule,
  sharedEntries,
} from "../../scripts/shared-map.js";

const thisDir = dirname(fileURLToPath(import.meta.url));
const webDir = resolve(thisDir, "..", "..");

describe("shared import map", () => {
  it("matches the installed shared dependencies in index.html", () => {
    const committed = readFileSync(resolve(webDir, "index.html"), "utf8");
    expect(importMapIsCurrent(committed, sharedEntries())).toBe(true);
  });

  it("matches the generated versions module", () => {
    const committed = readFileSync(resolve(thisDir, "versions.ts"), "utf8");
    expect(committed).toBe(renderVersionsModule(sharedEntries()));
  });
});
