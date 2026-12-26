import { act } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { COMPACT_QUERY } from "../src/use-media-query.js";

let phone = false;
const listeners = new Set<() => void>();

/** Phone viewport for the components that pick their layout in JavaScript. */
export function usePhoneViewport(): void {
  phone = true;
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return phone && query === COMPACT_QUERY;
    },
    media: query,
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  }));
}

/** Turn the phone: landscape is wide enough for the desktop layout. */
export function rotateToLandscape(): void {
  phone = false;
  act(() => {
    for (const listener of listeners) listener();
  });
}

afterEach(() => {
  listeners.clear();
  vi.unstubAllGlobals();
});
