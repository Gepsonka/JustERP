import { defineConfig } from "@playwright/test";

// Several checkouts (and agents) run the e2e suite at the same time: each
// picks its own port. The default is deliberately not Vite's 5173: reusing a
// developer's `pnpm dev` server would silently drop the closed-port pins
// below, because that server was built with the real API/Supabase URLs.
const port = Number(process.env["PLAYWRIGHT_PORT"] ?? "5199");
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
    // Both URLs point at a closed loopback port (issues #306, #308): any
    // request a spec forgot to stub must fail fast with a refused
    // connection (500 from the proxy) instead of reaching a developer's
    // real API or local Supabase, which would 401 the fake token and bounce
    // the app to `/login`. The shared `hermetic` test object additionally
    // fails any test that leaves an `/api` request unmocked, with the exact
    // URL, and closes any realtime WebSocket a spec did not stub.
    env: {
      VITE_SUPABASE_URL: "http://127.0.0.1:9",
      VITE_SUPABASE_ANON_KEY: "e2e-fake-anon-key",
      VITE_API_URL: "http://127.0.0.1:9",
    },
  },
});
