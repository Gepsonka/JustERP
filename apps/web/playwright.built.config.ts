import { defineConfig } from "@playwright/test";

// The built app, as the web image serves it: the shared bundles (`/shared/`,
// built by esbuild) behind the import map and the app built by `vite build`.
// The dev server of `playwright.config.ts` can't see what goes wrong there:
// `import.meta.env` exists in it and not in the shared bundles (issue #622).
// The `e2e` script runs this after the specs of `playwright.config.ts`, so the
// two never serve at once and share the port.
const port = Number(process.env.PLAYWRIGHT_PORT ?? "5199");
const baseURL = `http://127.0.0.1:${port}`;
const outDir = "dist/e2e-built";

export default defineConfig({
  testDir: "./e2e-built",
  retries: process.env.CI ? 2 : 0,
  reporter: "list",
  outputDir: "test-results/built",
  // The service worker would answer requests before the specs' stubs see them.
  use: { baseURL, serviceWorkers: "block", trace: "on-first-retry" },
  webServer: {
    command: [
      "pnpm exec vite-node scripts/build-shared.ts",
      `pnpm exec vite build --outDir ${outDir}`,
      `pnpm exec vite preview --outDir ${outDir} --host 127.0.0.1 --port ${port} --strictPort`,
    ].join(" && "),
    url: baseURL,
    timeout: 300_000,
    // A server that is already there may serve an older build.
    reuseExistingServer: false,
    // As in `playwright.config.ts`: the proxy targets are a closed port.
    env: {
      VITE_AUTH_URL: "http://127.0.0.1:9",
      VITE_API_URL: "http://127.0.0.1:9",
    },
  },
});
