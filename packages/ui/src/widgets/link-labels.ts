import { useEffect, useRef, useState } from "react";
import { useUiText } from "../text.js";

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

/**
 * Display title of a stored link id: `null` while it loads, a neutral text
 * when the record is gone, hidden from this user or has no name. The id itself
 * shows only where nobody can resolve it (no loader): it means nothing to people.
 */
export function useLinkLabel(id: string | null, loadLabel: LoadLabel | undefined): string | null {
  const { t } = useUiText();
  const [loaded, setLoaded] = useState<{ id: string; label: string | null } | null>(null);
  // The caller builds a fresh loader every render; only a new id reloads.
  const loader = useRef(loadLabel);
  useEffect(() => {
    loader.current = loadLabel;
  });
  useEffect(() => {
    const load = loader.current;
    if (id === null || load === undefined) return;
    const cached = readLinkLabelCache(id);
    const controller = new AbortController();
    const { signal } = controller;
    const label =
      cached !== undefined
        ? Promise.resolve(cached)
        : load(id, signal).then((found) => {
            if (!signal.aborted) writeLinkLabelCache(id, found);
            return found;
          });
    label
      // A failed lookup is not remembered: the next mount asks again.
      .catch(() => null)
      .then((found) => {
        if (!signal.aborted) setLoaded({ id, label: found });
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [id]);

  if (id === null) return null;
  // The cache answers at once: a title known on the page never flashes in late.
  const label = loaded?.id === id ? loaded.label : readLinkLabelCache(id);
  if (label === undefined) return loadLabel === undefined ? id : null;
  if (label === null) return t("ui.link.unavailable");
  return label === "" ? t("ui.link.unnamed") : label;
}
