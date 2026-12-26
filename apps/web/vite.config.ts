import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";
import { serviceWorkerPlugin } from "./scripts/service-worker-plugin.js";
import { sharedEntries, sharedPaths } from "./scripts/shared-map.js";

// Runtime frontend modules (ARCHITECTURE.md §17.5, Phase 2) import the
// shared dependencies bare; production serves them from `/shared/`
// behind the import map, so the app build externalizes the same
// specifiers to those versioned URLs. Every graph then shares one copy
// of React (hooks keep working across the boundary). Dev keeps Vite's
// normal pre-bundling: runtime modules there run against a second copy
// of the shared dependencies, so hook-using modules must be verified in
// a production build (`vite build && vite preview`).
const shared = sharedEntries();
const sharedUrls = sharedPaths(shared);

export default defineConfig(({ mode }) => {
  // Read the repo-root `.env` so local dev shares one set of URLs/keys.
  const env = loadEnv(mode, "../..", "VITE_");
  const apiTarget = env.VITE_API_URL ?? "http://127.0.0.1:8000";
  // The auth sidecar (BetterAuth) answers under /auth on the web origin,
  // so its session cookie stays first-party; only the public prefix is
  // forwarded (never the sidecar's /internal admin API).
  const authTarget = env.VITE_AUTH_URL ?? "http://127.0.0.1:8001";
  return {
    plugins: [react(), serviceWorkerPlugin()],
    envDir: "../..",
    server: {
      port: 5173,
      proxy: {
        "/api": { target: apiTarget, changeOrigin: true },
        "/auth/": { target: authTarget, changeOrigin: true, xfwd: true },
      },
    },
    build: {
      rollupOptions: {
        external: shared.map((entry) => entry.specifier),
        output: {
          paths: (id: string): string => sharedUrls[id] ?? id,
        },
      },
    },
    test: {
      environment: "justerp-jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});
