/**
 * Emits `/sw.js` with the production build (issue #108).
 *
 * The build id is a hash over everything the build ships, so it changes
 * exactly when the deployed files change. It goes into the worker (a changed
 * worker is how browsers notice a deployment) and into `index.html`, so a
 * page can tell whether a waiting worker is newer than itself.
 */
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import type { Plugin } from "vite";

const WORKER_ENTRY = resolve(fileURLToPath(new URL(".", import.meta.url)), "../src/pwa/sw.ts");
const BUILD_PLACEHOLDER = "%JUSTERP_BUILD_ID%";

function filesBelow(directory: string): string[] {
  if (!existsSync(directory)) return [];
  return readdirSync(directory, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => join(entry.parentPath, entry.name))
    .sort();
}

/** The worker with everything it imports; the build id is still a placeholder. */
async function bundleWorker(entry: string, buildFiles: string[]): Promise<string> {
  const result = await build({
    entryPoints: [entry],
    bundle: true,
    write: false,
    minify: true,
    format: "iife",
    target: "es2022",
    define: {
      __BUILD_ID__: JSON.stringify(BUILD_PLACEHOLDER),
      __BUILD_FILES__: JSON.stringify(buildFiles),
    },
  });
  const [file] = result.outputFiles;
  if (file === undefined) throw new Error("The service worker bundle is empty.");
  return file.text;
}

export function serviceWorkerPlugin(workerEntry = WORKER_ENTRY): Plugin {
  let publicDir = "";
  return {
    name: "justerp-service-worker",
    apply: "build",
    enforce: "post",
    configResolved(config) {
      publicDir = config.publicDir;
    },
    async generateBundle(_options, bundle) {
      const hash = createHash("sha256");
      for (const name of Object.keys(bundle).sort()) {
        const output = bundle[name];
        hash.update(name);
        if (output?.type === "asset") hash.update(output.source);
        else if (output !== undefined) hash.update(output.code);
      }
      for (const file of filesBelow(publicDir)) hash.update(readFileSync(file));
      const buildFiles = Object.keys(bundle)
        .filter((name) => name.startsWith("assets/"))
        .map((name) => `/${name}`)
        .sort();
      // The bundled text, not the entry file: a release that only changes the
      // cache rules must drop what the old rules let in.
      const worker = await bundleWorker(workerEntry, buildFiles);
      hash.update(worker);
      const buildId = hash.digest("hex").slice(0, 16);

      const page = bundle["index.html"];
      if (page?.type !== "asset" || !String(page.source).includes(BUILD_PLACEHOLDER)) {
        throw new Error(`index.html must contain ${BUILD_PLACEHOLDER} for the update check.`);
      }
      page.source = String(page.source).replace(BUILD_PLACEHOLDER, buildId);
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: worker.replaceAll(BUILD_PLACEHOLDER, buildId),
      });
    },
  };
}
