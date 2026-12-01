import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "justerp-jsdom",
    setupFiles: ["./tests/setup.ts"],
    include: ["tests/**/*.test.{ts,tsx}"],
  },
});
