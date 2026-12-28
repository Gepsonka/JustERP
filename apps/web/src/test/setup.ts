import "@testing-library/jest-dom/vitest";
import { frontendRegistry, useFeatureStore, useSessionStore, useUiStore } from "@justerp/engine";
import { cleanup, configure } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, expect } from "vitest";
import * as axeMatchers from "vitest-axe/matchers";
import { server } from "./msw/server.js";
import "../i18n/kernelCatalogs.js";
import { preloadTestMessages } from "./render.js";

expect.extend(axeMatchers);

// A busy machine needs more than the default second. Vitest's own limit is 5 s: a wait
// that ends before it says what is missing.
configure({ asyncUtilTimeout: 4000 });

afterEach(() => {
  cleanup();
});

// Suites that run the build tools use the node environment: no DOM to patch.
if (typeof window !== "undefined") {
  // jsdom ships neither PointerEvent nor the pointer-capture APIs; Radix
  // Select/DropdownMenu read `event.pointerType` on pointerdown and call
  // `hasPointerCapture`, so without these the trigger handler throws and
  // React unmounts the tree under test. user-event assigns the pointer
  // fields itself, so aliasing the constructor is enough.
  if (typeof window.PointerEvent === "undefined") {
    window.PointerEvent = window.MouseEvent as unknown as typeof PointerEvent;
  }
  for (const method of [
    "hasPointerCapture",
    "setPointerCapture",
    "releasePointerCapture",
  ] as const) {
    const proto = Element.prototype as unknown as Record<string, unknown>;
    if (typeof proto[method] === "undefined") {
      proto[method] = method === "hasPointerCapture" ? () => false : () => undefined;
    }
  }
}
// cmdk observes listbox resizes; jsdom does not ship ResizeObserver.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
}
// eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoView(): void {};
}

beforeAll(async () => {
  server.listen({ onUnhandledRequest: "error" });
  // English kernel catalog for the test i18n provider (issue 254):
  // preloaded once so translated assertions run deterministically.
  await preloadTestMessages();
});

afterEach(() => {
  server.resetHandlers();
  useSessionStore.getState().clearSession();
  // Feature verdicts (§9.12) are process-wide like the session: reset so
  // no test leaks gating state into the next file's suites.
  useFeatureStore.getState().reset();
  frontendRegistry.setAvailableFeatures(null);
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
