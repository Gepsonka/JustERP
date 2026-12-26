// @vitest-environment node
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { serviceWorkerPlugin } from "../../scripts/service-worker-plugin.js";

interface Output {
  type: "asset" | "chunk";
  source?: string;
  code?: string;
}

interface Build {
  /** What changes between two releases. */
  script?: string;
  publicFile?: string;
  cacheRule?: string;
}

let dir = "";

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "justerp-worker-"));
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

/** Run the plugin over a small bundle and return the ids it wrote. */
async function build({ script = "app()", publicFile = "a", cacheRule = "strict" }: Build = {}) {
  writeFileSync(join(dir, "policy.ts"), `export const rule = ${JSON.stringify(cacheRule)};`);
  writeFileSync(
    join(dir, "sw.ts"),
    'import { rule } from "./policy.js";\nconsole.log(__BUILD_ID__, __BUILD_FILES__, rule);',
  );
  mkdirSync(join(dir, "public"), { recursive: true });
  writeFileSync(join(dir, "public", "file.txt"), publicFile);
  const bundle: Record<string, Output> = {
    "index.html": { type: "asset", source: '<meta content="%JUSTERP_BUILD_ID%">' },
    "assets/index-D5LYr9Bi.js": { type: "chunk", code: script },
  };
  const plugin = serviceWorkerPlugin(join(dir, "sw.ts")) as unknown as {
    configResolved: (config: { publicDir: string }) => void;
    generateBundle: (options: object, bundle: Record<string, Output>) => Promise<void>;
  };
  plugin.configResolved({ publicDir: join(dir, "public") });
  let worker = "";
  await plugin.generateBundle.call(
    { emitFile: (file: { source: string }) => (worker = file.source) },
    {},
    bundle,
  );
  const id = /content="([0-9a-f]{16})"/.exec(bundle["index.html"]?.source ?? "")?.[1];
  return { id, worker };
}

describe("service worker build", () => {
  it("writes one id into the page and the worker", async () => {
    const { id, worker } = await build();
    expect(id).toBeDefined();
    expect(worker).toContain(id);
    expect(worker).not.toContain("%JUSTERP_BUILD_ID%");
  });

  it("keeps the id while nothing changes", async () => {
    expect((await build()).id).toBe((await build()).id);
  });

  it.each<[string, Build]>([
    ["a script", { script: "app(2)" }],
    ["a public file", { publicFile: "b" }],
    ["only a rule the worker imports", { cacheRule: "stricter" }],
  ])("gives a release that changes %s a new id", async (_what, change) => {
    expect((await build(change)).id).not.toBe((await build()).id);
  });

  it("tells the worker the build's own files", async () => {
    expect((await build()).worker).toContain('"/assets/index-D5LYr9Bi.js"');
  });
});
