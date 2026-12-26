import { useEffect, useRef, useState } from "react";
import { type UiText, useUiText } from "../text.js";

/** Resolves the title of a stored id: `null` when it cannot be read, `""` when it has none. */
export type LoadLabel = (id: string, signal: AbortSignal) => Promise<string | null>;

/**
 * How long a resolved link title stays valid. Renames (here, in another
 * tab, or by someone else) must show up without a reload, and a short TTL
 * bounds any cross-user or cross-tenant leakage even if a clear is missed.
 * `null` (an unreadable record) gets the same TTL so a granted record
 * becomes visible promptly.
 */
export const LINK_LABEL_TTL_MS = 60_000;

/**
 * Display titles resolved through `loadLabel`, shared by every combobox on
 * the page: opening ten rows linked to the same document resolves its title
 * once. Test-only reset lives next to the cache so suites stay isolated.
 */
const linkLabelCache = new Map<string, { label: string | null; at: number }>();

export function clearLinkLabelCache(): void {
  linkLabelCache.clear();
}

function readLinkLabelCache(id: string): string | null | undefined {
  const entry = linkLabelCache.get(id);
  if (entry === undefined) return undefined;
  if (Date.now() - entry.at >= LINK_LABEL_TTL_MS) {
    linkLabelCache.delete(id);
    return undefined;
  }
  return entry.label;
}

export function writeLinkLabelCache(id: string, label: string | null): void {
  linkLabelCache.set(id, { label, at: Date.now() });
}

/** What came of looking up a title: the title as {@link LoadLabel} gives it, or none yet. */
export type FoundTitle = { title: string | null } | "loading" | "failed";

/**
 * The text for a linked record, the same wherever a link shows. Never its id:
 * that means nothing to people.
 */
export function linkTitleText(t: UiText["t"], found: FoundTitle): string {
  if (found === "loading") return "…";
  if (found === "failed") return t("ui.link.title_failed");
  if (found.title === null) return t("ui.link.unavailable");
  return found.title === "" ? t("ui.link.unnamed") : found.title;
}

/** First wait before a failed look-up is repeated; it doubles every time, up to the longest. */
export const LINK_LABEL_RETRY_MS = 2_000;
export const LINK_LABEL_LONGEST_RETRY_MS = 60_000;

/**
 * Display title of a stored link id, `null` without an id. The id itself
 * shows only where nobody can resolve it (no loader).
 */
export function useLinkLabel(id: string | null, loadLabel: LoadLabel | undefined): string | null {
  const { t } = useUiText();
  const [loaded, setLoaded] = useState<{ id: string; found: FoundTitle } | null>(null);
  // The caller builds a fresh loader every render; only a new id reloads.
  const loader = useRef(loadLabel);
  useEffect(() => {
    loader.current = loadLabel;
  });
  useEffect(() => {
    if (id === null) return;
    const controller = new AbortController();
    const { signal } = controller;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const look = async (wait: number): Promise<void> => {
      const load = loader.current;
      if (load === undefined) return;
      try {
        let title = readLinkLabelCache(id);
        if (title === undefined) {
          title = await load(id, signal);
          if (signal.aborted) return;
          writeLinkLabelCache(id, title);
        }
        setLoaded({ id, found: { title } });
      } catch {
        if (signal.aborted) return;
        // Not remembered: whoever asks next gets a new try, and so does this one.
        setLoaded({ id, found: "failed" });
        retry = setTimeout(() => void look(Math.min(wait * 2, LINK_LABEL_LONGEST_RETRY_MS)), wait);
      }
    };
    void look(LINK_LABEL_RETRY_MS);
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, [id]);

  if (id === null) return null;
  if (loaded?.id === id) return linkTitleText(t, loaded.found);
  // The cache answers at once: a title known on the page never flashes in late.
  const title = readLinkLabelCache(id);
  if (title !== undefined) return linkTitleText(t, { title });
  return loadLabel === undefined ? id : linkTitleText(t, "loading");
}
