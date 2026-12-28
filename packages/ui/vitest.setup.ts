import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// A busy machine needs more than the default second. Vitest's own limit is 5 s: a wait
// that ends before it says what is missing.
configure({ asyncUtilTimeout: 4000 });

afterEach(() => {
  cleanup();
});

// The theme/token suites run in node (no jsdom); everything below needs a
// DOM and must stay skipped there.
if (typeof window !== "undefined") {
  // jsdom ships neither PointerEvent nor the pointer-capture APIs; Radix
  // Select/DropdownMenu/Popover read `event.pointerType` on pointerdown and
  // call `hasPointerCapture`, so without these the trigger handler throws and
  // React unmounts the tree under test. user-event assigns the pointer
  // fields itself, so aliasing the constructor is enough.
  if (typeof window.PointerEvent === "undefined") {
    // SAFETY: jsdom has no PointerEvent; user-event fills in the pointer
    // fields itself, so aliasing the MouseEvent constructor is sufficient.
    window.PointerEvent = window.MouseEvent as unknown as typeof window.PointerEvent;
  }
  for (const method of [
    "hasPointerCapture",
    "setPointerCapture",
    "releasePointerCapture",
  ] as const) {
    // SAFETY: jsdom has no pointer-capture APIs; Radix only reads the
    // boolean from hasPointerCapture and ignores the void returns.
    const proto = Element.prototype as unknown as Record<string, unknown>;
    if (typeof proto[method] === "undefined") {
      proto[method] = method === "hasPointerCapture" ? () => false : () => undefined;
    }
  }
  // cmdk observes listbox resizes; jsdom does not ship ResizeObserver.
  if (typeof globalThis.ResizeObserver === "undefined") {
    // SAFETY: jsdom has no ResizeObserver; cmdk only calls
    // observe/unobserve/disconnect, which are safe no-ops in tests.
    globalThis.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    };
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
  if (!Element.prototype.scrollIntoView) {
    Element.prototype.scrollIntoView = function scrollIntoView(): void {};
  }
}
