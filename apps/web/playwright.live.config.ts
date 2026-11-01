import { defineConfig } from "@playwright/test";
import { loadStackFile, stackEnv } from "./e2e-live/stack-env.js";

/** Ports unique to issue #58 so parallel tickets never collide. */
const webPort = Number(process.env["PLAYWRIGHT_PORT"] ?? "5258");
const apiPort = Number(process.env["PLAYWRIGHT_API_PORT"] ?? "5958");
const baseURL = `http://127.0.0.1:${webPort}`;
const apiURL = `http://127.0.0.1:${apiPort}`;

const stackFile = loadStackFile();
const supabaseUrl = stackEnv("SUPABASE_URL");
const anonKey = stackEnv("SUPABASE_ANON_KEY");
const viteSupabaseUrl =
  process.env["VITE_SUPABASE_URL"] ?? stackFile["VITE_SUPABASE_URL"] ?? supabaseUrl;
const viteAnonKey = process.env["VITE_SUPABASE_ANON_KEY"] ?? anonKey;

export default defineConfig({
  testDir: "./e2e-live",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 2 : 0,
  reporter: "list",
  globalSetup: "./e2e-live/global-setup.ts",
  use: { baseURL, trace: "on-first-retry" },
  webServer: [
    {
      command: `uv run --package erp-api uvicorn erp_api.main:app --host 127.0.0.1 --port ${apiPort}`,
      url: `${apiURL}/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      env: {
        ...process.env,
        DATABASE_URL: stackEnv("DATABASE_URL"),
        ENGINE_DATABASE_URL: stackEnv("ENGINE_DATABASE_URL"),
        SUPABASE_URL: supabaseUrl,
        SUPABASE_SERVICE_ROLE_KEY: stackEnv("SUPABASE_SERVICE_ROLE_KEY"),
        VITE_SUPABASE_URL: viteSupabaseUrl,
        VITE_SUPABASE_ANON_KEY: viteAnonKey,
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
  ],
});
