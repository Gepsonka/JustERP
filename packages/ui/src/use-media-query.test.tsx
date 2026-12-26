// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import defaultTheme from "tailwindcss/defaultTheme";
import { afterEach, describe, expect, it, vi } from "vitest";
import { COMPACT_QUERY, useIsCompact } from "./use-media-query.js";

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A media query list whose answer the test can change. */
function stubViewport(initial: boolean): {
  set: (matches: boolean) => void;
  listeners: Set<() => void>;
} {
  let matches = initial;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", () => ({
    get matches() {
      return matches;
    },
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  }));
  return {
    listeners,
    set: (next) => {
      matches = next;
      for (const listener of listeners) listener();
    },
  };
}

describe("useIsCompact", () => {
  it("switches exactly where Tailwind's md: classes do", () => {
    expect(COMPACT_QUERY).toBe(`not all and (min-width: ${defaultTheme.screens.md})`);
  });

  it("knows the layout in the first render, so the wrong one never flashes", () => {
    stubViewport(true);
    const seen: boolean[] = [];

    renderHook(() => {
      seen.push(useIsCompact());
    });

    expect(seen[0]).toBe(true);
    expect(seen).not.toContain(false);
  });

  it("follows a rotation and stops listening on unmount", () => {
    const viewport = stubViewport(true);
    const { result, unmount } = renderHook(() => useIsCompact());

    act(() => viewport.set(false));
    expect(result.current).toBe(false);

    unmount();
    expect(viewport.listeners.size).toBe(0);
  });

  it("uses the wide layout where matchMedia does not exist", () => {
    vi.stubGlobal("matchMedia", undefined);
    const { result } = renderHook(() => useIsCompact());
    expect(result.current).toBe(false);
  });
});
