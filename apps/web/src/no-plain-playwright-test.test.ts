import { readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const folders = ["e2e", "e2e-built"].map((folder) => join(web, folder));

/**
 * The hermetic auto-fixture is what fails a spec that leaves an API request
 * unmocked and closes unstubbed realtime sockets. A spec importing the plain
 * Playwright `test` silently opts out of both, so every spec must take its
 * `test` from `./hermetic.js` instead. This check lives in the unit suite
 * because the repository has no ESLint config to carry a no-restricted-imports
 * rule.
 */
function specFiles(): string[] {
  return folders.flatMap((folder) =>
    readdirSync(folder)
      .filter((entry) => entry.endsWith(".spec.ts"))
      .map((entry) => join(folder, entry)),
  );
}

const PLAYWRIGHT_IMPORT = /import\s+(type\s+)?([\s\S]*?)\s+from\s+["']@playwright\/test["'];/g;
const HERMETIC_IMPORT = /import\s*\{([\s\S]*?)\}\s*from\s+["'](?:\.|\.\.\/e2e)\/hermetic\.js["'];/;

function plainTestImports(source: string): boolean {
  for (const match of source.matchAll(PLAYWRIGHT_IMPORT)) {
    const typeOnly = match[1] !== undefined;
    const clause = match[2] ?? "";
    if (!typeOnly && /\btest\b/.test(clause)) return true;
  }
  return false;
}

describe("hermetic e2e guard", () => {
  it("makes every spec use the hermetic test object", () => {
    const violations = specFiles().flatMap((path) => {
      const source = readFileSync(path, "utf8");
      const issues: string[] = [];
      if (plainTestImports(source)) {
        issues.push(`${path}: imports \`test\` from @playwright/test`);
      }
      const hermetic = HERMETIC_IMPORT.exec(source);
      if (hermetic === null || !/\btest\b/.test(hermetic[1] ?? "")) {
        issues.push(`${path}: does not import \`test\` from ./hermetic.js`);
      }
      return issues;
    });
    expect(violations).toEqual([]);
  });
});
