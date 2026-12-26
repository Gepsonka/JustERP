import { useCallback, useEffect, useRef, useState } from "react";
import type { LinkOption, LinkWidgetExtra } from "./LinkWidget.js";

const NO_OPTIONS: LinkOption[] = [];

export interface LinkSearch {
  options: LinkOption[];
  /** The options answer exactly what is typed now. */
  settled: boolean;
  pending: boolean;
  failed: boolean;
  /** Searches at once, without waiting for more typing; `null` when a newer search took over. */
  searchNow: (query: string) => Promise<LinkOption[] | null>;
}

/** Text a match can be known by, compared without case. */
export function linkOptionIs(option: LinkOption, text: string): boolean {
  const wanted = text.trim().toLocaleLowerCase();
  return [option.label, option.name].some((known) => known?.toLocaleLowerCase() === wanted);
}

/** The one option a typed text can only mean: an exact name, or the only match. */
export function onlyMatch(options: LinkOption[], text: string): LinkOption | undefined {
  const exact = options.filter((option) => linkOptionIs(option, text));
  if (exact.length === 1) return exact[0];
  return options.length === 1 ? options[0] : undefined;
}

/**
 * Options for the typed text, searched through `extra.onSearch` a moment after
 * the last keystroke. A newer search aborts the one before it, and a failed
 * one keeps the previous options.
 */
export function useLinkSearch(query: string, extra: LinkWidgetExtra): LinkSearch {
  const { onSearch, searchDelay = 250, initialOptions = NO_OPTIONS } = extra;
  const [result, setResult] = useState<{ query: string; options: LinkOption[] } | null>(null);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const running = useRef<AbortController | null>(null);
  // The renderer builds a fresh callback every render: only typing may
  // restart the wait.
  const search = useRef(onSearch);
  useEffect(() => {
    search.current = onSearch;
  });

  const searchNow = useCallback(async (text: string): Promise<LinkOption[] | null> => {
    running.current?.abort();
    if (search.current === undefined) return null;
    const controller = new AbortController();
    running.current = controller;
    setPending(true);
    setFailed(false);
    try {
      const options = await search.current(text, controller.signal);
      if (controller.signal.aborted) return null;
      setResult({ query: text, options });
      setPending(false);
      return options;
    } catch {
      if (controller.signal.aborted) return null;
      setFailed(true);
      setPending(false);
      return [];
    }
  }, []);

  const blank = query.trim() === "";
  const remote = onSearch !== undefined;
  useEffect(() => {
    if (blank || !remote) return;
    const timer = setTimeout(() => void searchNow(query), searchDelay);
    return () => clearTimeout(timer);
  }, [query, blank, remote, searchDelay, searchNow]);
  useEffect(() => () => running.current?.abort(), []);

  if (blank || !remote) {
    return { options: initialOptions, settled: true, pending: false, failed: false, searchNow };
  }
  return {
    options: result?.options ?? initialOptions,
    settled: result?.query === query && !pending,
    pending,
    failed,
    searchNow,
  };
}
