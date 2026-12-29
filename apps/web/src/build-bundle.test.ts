// @vitest-environment node
import { execFile } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const run = promisify(execFile);
const web = join(import.meta.dirname, "..");

let dir = "";

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "justerp-module-"));
  mkdirSync(join(dir, "frontend", "src"), { recursive: true });
  writeFileSync(join(dir, "module.yaml"), "name: xrt\nversion: 0.1.0\n");
  writeFileSync(join(dir, "frontend", "package.json"), '{ "name": "@scratch/xrt" }');
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

async function buildBundle(source: string): Promise<Record<string, unknown>> {
  writeFileSync(join(dir, "frontend", "src", "index.ts"), source);
  await run(
    "pnpm",
    ["exec", "vite-node", "scripts/build-bundle.ts", "--", "--package-dir", join(dir, "frontend")],
    { cwd: web },
  );
  const manifest = readFileSync(join(dir, "frontend", "dist", "bundle.json"), "utf8");
  return JSON.parse(manifest) as Record<string, unknown>;
}

describe("build:bundle", () => {
  it("lists the paths of every route, those outside the menu too", async () => {
    const manifest = await buildBundle(`
      import { defineFrontendModule } from "@justerp/engine";
      import { Button } from "@justerp/ui";
      import { createElement } from "react";
      const Page = () => createElement(Button, null, "x");
      export default defineFrontendModule({
        name: "xrt",
        routes: [
          { path: "/xrt", component: Page },
          { path: "/app/xrt/board/:id", component: Page },
        ],
      });
    `);
    expect(manifest.routes).toEqual(["/xrt", "/app/xrt/board/:id"]);
  }, 60_000);

  it("ends although the module left a timer running", async () => {
    // It stops by itself after a while, so that a build that waits for it leaves no process behind.
    const manifest = await buildBundle(`
      const timer = setInterval(() => undefined, 1_000);
      setTimeout(() => clearInterval(timer), 90_000);
      export default { name: "xrt", routes: [{ path: "/xrt" }] };
    `);
    expect(manifest.routes).toEqual(["/xrt"]);
  }, 60_000);

  it("fails, saying why, on a module that only runs in a browser", async () => {
    await expect(
      buildBundle(`
        export default { name: "xrt", title: window.location.href };
      `),
    ).rejects.toThrow(/Cannot read the module's routes/);
  }, 60_000);
});
