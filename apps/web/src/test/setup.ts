import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll } from "vitest";
import { useSessionStore, useUiStore } from "@justerp/engine";
import { server } from "./msw/server.js";

afterEach(() => {
  cleanup();
});

// cmdk observes listbox resizes; jsdom does not ship ResizeObserver.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  } as unknown as typeof ResizeObserver;
}
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoView(): void {};
}

beforeAll(() => {
  server.listen({ onUnhandledRequest: "error" });
});

afterEach(() => {
  server.resetHandlers();
  useSessionStore.getState().clearSession();
  useUiStore.getState().clearToasts();
  // Every test starts with the shell chrome closed. The Radix-based
  // palette/sheet are modal (background gets aria-hidden while open), so a
  // leaked open state would hide the page under test from role queries.
  useUiStore.getState().setCommandPaletteOpen(false);
  useUiStore.setState({ sidebarOpen: true });
});

afterAll(() => {
  server.close();
});
