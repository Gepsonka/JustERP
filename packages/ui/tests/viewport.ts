import { afterEach, vi } from "vitest";
import { COMPACT_QUERY } from "../src/use-media-query.js";

/** Phone viewport for the components that pick their layout in JavaScript. */
export function usePhoneViewport(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === COMPACT_QUERY,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});
