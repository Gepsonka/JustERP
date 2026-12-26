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

const LETTER = /[\p{L}\p{N}]/u;

/**
 * Whether the text is the beginning of a word in the name: "wid" or "red" for
 * "Widget red". A word with a digit in it counts as a code and must be there
 * as a whole: neither "SKU-1" nor "SKU" stands for "SKU-10".
 */
function beginsWord(name: string, text: string): boolean {
  for (let at = name.indexOf(text); at !== -1; at = name.indexOf(text, at + 1)) {
    const end = at + text.length;
    const rest = /^\S*/.exec(name.slice(end))?.[0] ?? "";
    const word = (/\S*$/.exec(name.slice(0, end))?.[0] ?? "") + rest;
    const starts = at === 0 || !LETTER.test(name.charAt(at - 1));
    // Punctuation behind a word does not make it longer.
    const complete = /^[,;:.)]*$/.test(rest);
    if (starts && (complete || !/\d/.test(word))) return true;
  }
  return false;
}

/**
 * The one record a text can only mean when nobody saw the matches: the one
 * with exactly this name or one of its codes, or the only match if a word of its name
 * begins like the text. Otherwise why there is none.
 */
export function recordMeant(
  options: LinkOption[],
  text: string,
): LinkOption | "none" | "several" | "unlike" {
  const wanted = text.trim().toLocaleLowerCase();
  const exact = options.filter((option) =>
    [option.label, option.name, ...(option.codes ?? [])].some(
      (known) => known?.toLocaleLowerCase() === wanted,
    ),
  );
  const [first, second] = exact.length === 1 ? exact : options;
  if (first === undefined) return "none";
  if (second !== undefined) return "several";
  if (exact.length === 1 || beginsWord(first.label.toLocaleLowerCase(), wanted)) return first;
  return "unlike";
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
