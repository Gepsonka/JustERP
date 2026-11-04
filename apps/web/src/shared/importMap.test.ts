import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  importMapIsCurrent,
  installedVersion,
  packageDir,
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

  it("resolves react-router from the app's react-router-dom, not the docs hoist", () => {
    // The shell builds against react-router-dom@7, whose companion is
    // react-router@7 (same lockstep version) — never docs' react-router@5.
    const dom = installedVersion("react-router-dom");
    expect(dom.split(".")[0]).toBe("7");
    expect(installedVersion("react-router")).toBe(dom);
    // Transitive lookup never falls through to the `.pnpm` hoist that
    // carries docs' react-router@5.
    const hoist = resolve(webDir, "..", "..", "node_modules", ".pnpm", "node_modules");
    expect(dirname(packageDir("react-router"))).not.toBe(hoist);
    expect(packageDir("react-router")).not.toBe(resolve(hoist, "react-router"));
  });

  it("ignores the pnpm virtual hoist (NODE_PATH) when resolving", () => {
    const repoRoot = resolve(webDir, "..", "..");
    const before = process.env["NODE_PATH"];
    // `.pnpm/node_modules` hoists docs' react-router@5; the shell must
    // still resolve the app's react-router@7 from its parent.
    process.env["NODE_PATH"] = resolve(repoRoot, "node_modules", ".pnpm", "node_modules");
    try {
      expect(installedVersion("react-router")).toBe(installedVersion("react-router-dom"));
      expect(installedVersion("react")).toBe(installedVersion("react-dom"));
    } finally {
      if (before === undefined) delete process.env["NODE_PATH"];
      else process.env["NODE_PATH"] = before;
    }
  });
});
