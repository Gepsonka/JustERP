import { defineConfig } from "@playwright/test";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const thisDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(thisDir, "..", "..");

/** Ports unique to issue #58 so parallel tickets never collide. */
const webPort = Number(process.env["PLAYWRIGHT_PORT"] ?? "5258");
const apiPort = Number(process.env["PLAYWRIGHT_API_PORT"] ?? "5958");
const baseURL = `http://127.0.0.1:${webPort}`;
const apiURL = `http://127.0.0.1:${apiPort}`;

/** Read one KEY=VALUE file (`.stack.env`) without logging its values. */
function loadStackEnvFile(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of [".stack.env", ".stack-demo.env"]) {
    try {
      const text = readFileSync(resolve(repoRoot, name), "utf8");
      for (const line of text.split("\n")) {
        const trimmed = line.trim();
        if (trimmed === "" || trimmed.startsWith("#")) continue;
        const eq = trimmed.indexOf("=");
        if (eq < 0) continue;
        const key = trimmed.slice(0, eq).trim();
        let value = trimmed.slice(eq + 1).trim();
        if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1);
        if (key !== "") out[key] = value;
      }
      break;
    } catch {
      continue;
    }
  }
  return out;
}

const stackFile = loadStackEnvFile();
const supabaseUrl =
  process.env["SUPABASE_URL"] ??
  process.env["VITE_SUPABASE_URL"] ??
  stackFile["SUPABASE_URL"] ??
  "";
const anonKey =
  process.env["SUPABASE_ANON_KEY"] ??
  process.env["VITE_SUPABASE_ANON_KEY"] ??
  stackFile["SUPABASE_ANON_KEY"] ??
  "";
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
        DATABASE_URL: process.env["DATABASE_URL"] ?? stackFile["DATABASE_URL"] ?? "",
        ENGINE_DATABASE_URL:
          process.env["ENGINE_DATABASE_URL"] ?? stackFile["ENGINE_DATABASE_URL"] ?? "",
        SUPABASE_URL: supabaseUrl,
        SUPABASE_SERVICE_ROLE_KEY:
          process.env["SUPABASE_SERVICE_ROLE_KEY"] ?? stackFile["SUPABASE_SERVICE_ROLE_KEY"] ?? "",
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
