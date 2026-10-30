import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll } from "vitest";
import { useSessionStore, useUiStore } from "@justerp/engine";
import { server } from "./msw/server.js";

afterEach(() => {
  cleanup();
});

beforeAll(() => {
  server.listen({ onUnhandledRequest: "error" });
});

afterEach(() => {
  server.resetHandlers();
  useSessionStore.getState().clearSession();
  useUiStore.getState().clearToasts();
});

afterAll(() => {
  server.close();
});
