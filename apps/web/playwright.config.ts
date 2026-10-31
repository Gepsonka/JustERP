import { defineConfig } from "@playwright/test";

// Several checkouts (and agents) run the e2e suite at the same time: each picks its own port.
const port = Number(process.env["PLAYWRIGHT_PORT"] ?? "5173");
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  retries: process.env.CI ? 2 : 0,
  reporter: "list",
  use: { baseURL, trace: "on-first-retry" },
  webServer: {
    command: `pnpm dev --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL,
    reuseExistingServer: !process.env.CI,
    // Hermetic e2e: specs mock Supabase Auth at the network layer, but the
    // client still needs a URL + key at build time. These are dummies.
    env: {
      VITE_SUPABASE_URL: "http://127.0.0.1:54321",
      VITE_SUPABASE_ANON_KEY: "e2e-fake-anon-key",
    },
  },
});
