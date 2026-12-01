import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
});

// jsdom ships neither PointerEvent nor the pointer-capture APIs; Radix
// Select reads `event.pointerType` and calls `hasPointerCapture`, so the
// statement period pickers cannot open without these shims.
if (typeof window.PointerEvent === "undefined") {
  window.PointerEvent = window.MouseEvent as unknown as typeof PointerEvent;
}
for (const method of ["hasPointerCapture", "setPointerCapture", "releasePointerCapture"] as const) {
  const proto = Element.prototype as unknown as Record<string, unknown>;
  if (typeof proto[method] === "undefined") {
    proto[method] = method === "hasPointerCapture" ? () => false : () => undefined;
  }
}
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
