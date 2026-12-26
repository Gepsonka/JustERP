import { useCallback, useSyncExternalStore } from "react";

/**
 * Phone layout condition: the exact complement of Tailwind's `md:`, so a
 * component that picks its markup here and one that only uses `max-md:` /
 * `md:` classes switch at the same width.
 */
export const COMPACT_QUERY = "not all and (min-width: 768px)";

function queryList(query: string): MediaQueryList | null {
  // jsdom (and very old browsers) lack matchMedia: those get the wide layout.
  return typeof window.matchMedia === "function" ? window.matchMedia(query) : null;
}

/**
 * Whether a media query matches. The answer is read during the first render,
 * not in an effect, so the first paint already has the right layout.
 */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (notify: () => void) => {
      const list = queryList(query);
      if (list === null) return () => undefined;
      list.addEventListener("change", notify);
      return () => list.removeEventListener("change", notify);
    },
    [query],
  );
  return useSyncExternalStore(
    subscribe,
    () => queryList(query)?.matches ?? false,
    () => false,
  );
}

/** True on phone-width screens, where lists and child tables become cards. */
export function useIsCompact(): boolean {
  return useMediaQuery(COMPACT_QUERY);
}
