import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * `@justerp/engine` is also built by esbuild into the shared modules that runtime-loaded bundles import
 * (issue 67). A Vite-only API in the library (`import.meta.glob`, `import.meta.env`) is `undefined`
 * there and breaks every runtime bundle at import time, so the library must not call one: the app
 * passes such values in (see `registerKernelCatalogs`).
 */
function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

describe("engine-web stays bundler-neutral", () => {
  it("does not call Vite-only import.meta APIs", () => {
    const offenders: string[] = [];
    for (const file of sourceFiles(resolve(__dirname, "../src"))) {
      const code = readFileSync(file, "utf8")
        .split("\n")
        .filter((line) => !/^\s*(\*|\/\/|\/\*)/.test(line))
        .join("\n");
      if (/import\.meta\.glob\b|import\.meta\.env\./.test(code)) offenders.push(file);
    }
    expect(offenders).toEqual([]);
  });
});
