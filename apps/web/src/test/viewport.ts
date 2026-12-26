import { COMPACT_QUERY } from "@justerp/ui";
import { vi } from "vitest";

/** Phone viewport for components that pick their layout in JavaScript. Undo with `vi.unstubAllGlobals()`. */
export function usePhoneViewport(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === COMPACT_QUERY,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}
