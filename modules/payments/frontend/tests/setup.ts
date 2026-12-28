import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// A busy machine needs more than the default second. Vitest's own limit is 5 s: a wait
// that ends before it says what is missing.
configure({ asyncUtilTimeout: 4000 });

afterEach(() => {
  cleanup();
});

// The account picker (cmdk) observes its list and scrolls to the marked
// match; jsdom ships neither.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
}
// eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom lacks this API although lib.dom types it as always present
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoView(): void {};
}

// Radix selects use pointer APIs jsdom does not have.
Object.assign(window.HTMLElement.prototype, {
  hasPointerCapture: () => false,
  setPointerCapture: () => undefined,
  releasePointerCapture: () => undefined,
});
