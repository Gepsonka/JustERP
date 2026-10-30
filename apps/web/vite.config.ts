import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  // Read the repo-root `.env` so local dev shares one set of URLs/keys.
  const env = loadEnv(mode, "../..", "VITE_");
  const apiTarget = env["VITE_API_URL"] ?? "http://127.0.0.1:8000";
  return {
    plugins: [react()],
    envDir: "../..",
    server: {
      port: 5173,
      proxy: {
        "/api": { target: apiTarget, changeOrigin: true },
      },
    },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});
