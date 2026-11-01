import { defineConfig } from "@playwright/test";
import { jwtEnv, loadStackFile, stackEnv } from "./e2e-live/stack-env.js";

/**
 * Live-stack Playwright project (issue #58, Phase 2 exit criterion).
 *
 * Fixed ports per the harness rule (web `5200 + N % 700`, API
 * `8100 + N % 700` with N = 58): 5258 for the web dev server, 8158 for
 * the API. Neither collides with the default dev ports (5173/8000) nor
 * with another ticket's pair. The API and web servers start only when
 * the ticket's stack env is present (`DATABASE_URL` and `SUPABASE_URL`
 * non-empty); otherwise no server starts and the specs skip via the
 * `skipped` flag from the global setup (a missing stack under `CI` is
 * a hard failure there, never a silent pass).
 */
const webPort = Number(process.env["PLAYWRIGHT_PORT"] ?? "5258");
const apiPort = Number(process.env["PLAYWRIGHT_API_PORT"] ?? "8158");
const baseURL = `http://127.0.0.1:${webPort}`;
const apiURL = `http://127.0.0.1:${apiPort}`;

const stackFile = loadStackFile();
const supabaseUrl = stackEnv("SUPABASE_URL");
const anonKey = stackEnv("SUPABASE_ANON_KEY");
const databaseUrl = stackEnv("DATABASE_URL");
const stackPresent = databaseUrl !== "" && supabaseUrl !== "";
const viteSupabaseUrl =
  process.env["VITE_SUPABASE_URL"] ?? stackFile["VITE_SUPABASE_URL"] ?? supabaseUrl;
const viteAnonKey = process.env["VITE_SUPABASE_ANON_KEY"] ?? anonKey;
const jwt = jwtEnv(supabaseUrl);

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
            ENGINE_DATABASE_URL: stackEnv("ENGINE_DATABASE_URL"),
            SUPABASE_URL: supabaseUrl,
            SUPABASE_SERVICE_ROLE_KEY: stackEnv("SUPABASE_SERVICE_ROLE_KEY"),
            VITE_SUPABASE_URL: viteSupabaseUrl,
            VITE_SUPABASE_ANON_KEY: viteAnonKey,
            JWT_JWKS_URL:
              stackEnv("JWT_JWKS_URL") !== "" ? stackEnv("JWT_JWKS_URL") : jwt.JWT_JWKS_URL,
            JWT_ISS: stackEnv("JWT_ISS") !== "" ? stackEnv("JWT_ISS") : jwt.JWT_ISS,
            JWT_AUD: stackEnv("JWT_AUD") !== "" ? stackEnv("JWT_AUD") : jwt.JWT_AUD,
          },
        },
        {
          command: `pnpm dev --host 127.0.0.1 --port ${webPort} --strictPort`,
          url: baseURL,
          reuseExistingServer: !process.env.CI,
          timeout: 120_000,
          env: {
            ...process.env,
            VITE_SUPABASE_URL: viteSupabaseUrl,
            VITE_SUPABASE_ANON_KEY: viteAnonKey,
            VITE_API_URL: apiURL,
          },
        },
      ]
    : [],
});
