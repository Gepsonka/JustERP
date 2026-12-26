import { useEffect, useRef, useState } from "react";
import type { LinkOption, LinkWidgetExtra } from "./LinkWidget.js";

const NO_OPTIONS: LinkOption[] = [];

export interface LinkSearch {
  options: LinkOption[];
  /** The options answer exactly what is typed now. */
  settled: boolean;
  pending: boolean;
  /** The search for what is typed now did not work. */
  failed: boolean;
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

/** The search of a widget that has its options and no callback to ask for more. */
export function searchLocally(options: LinkOption[], text: string): Promise<LinkOption[]> {
  const wanted = text.trim().toLocaleLowerCase();
  return Promise.resolve(
    options.filter(({ label, name }) =>
      `${label} ${name ?? ""}`.toLocaleLowerCase().includes(wanted),
    ),
  );
}

/**
 * Options for the typed text, searched through `extra.onSearch` a moment after
 * the last keystroke. A newer search aborts the one before it, and so does
 * closing the box (an empty query); a failed one keeps the previous options.
 */
export function useLinkSearch(query: string, extra: LinkWidgetExtra): LinkSearch {
  const { onSearch, searchDelay = 250, initialOptions = NO_OPTIONS } = extra;
  const [result, setResult] = useState<{ query: string; options: LinkOption[] } | null>(null);
  const [pending, setPending] = useState(false);
  const [failedQuery, setFailedQuery] = useState<string | null>(null);
  // The renderer builds a fresh callback every render: only typing may
  // restart the wait.
  const search = useRef(onSearch);
  useEffect(() => {
    search.current = onSearch;
  });

  const blank = query.trim() === "";
  const remote = onSearch !== undefined;
  useEffect(() => {
    if (blank || !remote) return;
    const controller = new AbortController();
    const { signal } = controller;
    const run = async (): Promise<void> => {
      if (search.current === undefined) return;
      setPending(true);
      setFailedQuery(null);
      try {
        const options = await search.current(query, signal);
        if (!signal.aborted) setResult({ query, options });
      } catch {
        if (!signal.aborted) setFailedQuery(query);
      }
      if (!signal.aborted) setPending(false);
    };
    const timer = setTimeout(() => void run(), searchDelay);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, blank, remote, searchDelay]);

  if (blank || !remote) {
    return { options: initialOptions, settled: true, pending: false, failed: false };
  }
  return {
    options: result?.options ?? initialOptions,
    settled: result?.query === query && !pending && failedQuery !== query,
    pending,
    failed: failedQuery === query && !pending,
  };
}
