import { defineConfig } from "@playwright/test";
import { jwtEnv, loadStackFile, stackEnv } from "./e2e-live/stack-env.js";

/**
 * Live-stack Playwright project (issue #58, Phase 2 exit criterion).
 *
 * Fixed pilot ports: 5258 for the web dev server, 8158 for the API
 * (19158 for its internal listener unless the stack names another).
 * Neither collides with the default dev ports (5173/8000) nor with
 * another ticket's pair. The API and web servers start only when
 * the ticket's stack env is present (`DATABASE_URL` and `AUTH_URL`, the
 * running auth sidecar, non-empty); otherwise no server starts and the
 * specs skip via the
 * `skipped` flag from the global setup (a missing stack under `CI` is
 * a hard failure there, never a silent pass).
 */
const webPort = Number(process.env.PLAYWRIGHT_PORT ?? "5258");
const apiPort = Number(process.env.PLAYWRIGHT_API_PORT ?? "8158");
const baseURL = `http://127.0.0.1:${webPort}`;
const apiURL = `http://127.0.0.1:${apiPort}`;

const stackFile = loadStackFile();
const authUrl = stackEnv("AUTH_URL");
const databaseUrl = stackEnv("DATABASE_URL");
const stackPresent = databaseUrl !== "" && authUrl !== "";
const viteAuthUrl = process.env.VITE_AUTH_URL ?? stackFile.VITE_AUTH_URL ?? authUrl;
// The API's internal listener the sidecar fetches token claims from: the
// port of the stack's ENGINE_INTERNAL_URL (never the public API port).
const engineInternalPort = new URL(stackEnv("ENGINE_INTERNAL_URL") || "http://127.0.0.1:19158")
  .port;
const jwt = jwtEnv(authUrl);

export default defineConfig({
  testDir: "./e2e-live",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 2 : 0,
  reporter: "list",
  globalSetup: "./e2e-live/global-setup.ts",
  globalTeardown: "./e2e-live/global-teardown.ts",
  use: { baseURL, trace: "on-first-retry" },
  webServer: stackPresent
    ? [
        {
          command: `uv run --package erp-api uvicorn erp_api.main:app --host 127.0.0.1 --port ${apiPort}`,
          url: `${apiURL}/health`,
          reuseExistingServer: !process.env.CI,
          timeout: 120_000,
          env: {
            ...process.env,
            DATABASE_URL: databaseUrl,
            AUTH_INTERNAL_URL: stackEnv("AUTH_INTERNAL_URL"),
            AUTH_INTERNAL_SECRET: stackEnv("AUTH_INTERNAL_SECRET"),
            ENGINE_INTERNAL_HOST: "127.0.0.1",
            ENGINE_INTERNAL_PORT: engineInternalPort,
            JWT_JWKS_URL: jwt.JWT_JWKS_URL,
            JWT_ISS: jwt.JWT_ISS,
            JWT_AUD: jwt.JWT_AUD,
          },
        },
        {
          command: `pnpm dev --host 127.0.0.1 --port ${webPort} --strictPort`,
          url: baseURL,
          reuseExistingServer: !process.env.CI,
          timeout: 120_000,
          env: {
            ...process.env,
            VITE_AUTH_URL: viteAuthUrl,
            VITE_API_URL: apiURL,
          },
        },
      ]
    : [],
});
