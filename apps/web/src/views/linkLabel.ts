/**
 * Stored-link title resolution for the form's link widgets (issue #158).
 * Lives outside the component file so the label-cache behaviour stays
 * unit-testable without mounting the form.
 */
import { LINK_LABEL_TTL_MS } from "@justerp/ui";
import { recordTitle, type EntityMeta } from "@justerp/engine";
import { getApi } from "../app/api.js";

/** Compiled metadata shared across the fields of one form. */
export async function cachedTargetMeta(
  cache: Map<string, EntityMeta>,
  target: string,
  signal: AbortSignal,
): Promise<EntityMeta> {
  const hit = cache.get(target);
  if (hit !== undefined) return hit;
  const result = await getApi().getMeta(target, { signal });
  cache.set(target, result.data);
  return result.data;
}

/**
 * Title of a stored link id for the combobox trigger, resolved with a plain
 * get and shared across fields so one form fires one request per id.
 * Records the caller cannot read resolve to `null` (raw id stays visible)
 * instead of failing the form. Entries carry the same 60-second TTL as the
 * widget cache so a mounted form picks up renames and tenant switches.
 *
 * An aborted lookup (StrictMode's simulated unmount aborts the first load)
 * must never poison the cache: only a genuine unreadable record (403/404)
 * caches null, so the widget's retry refetches instead of resolving the
 * poisoned null forever.
 */
export async function loadLinkLabel(
  target: string,
  metaCache: Map<string, EntityMeta>,
  labelCache: Map<string, { label: string | null; at: number }>,
  id: string,
  signal: AbortSignal,
): Promise<string | null> {
  const hit = labelCache.get(id);
  if (hit !== undefined) {
    if (Date.now() - hit.at < LINK_LABEL_TTL_MS) return hit.label;
    labelCache.delete(id);
  }
  const now = Date.now();
  try {
    const targetMeta = await cachedTargetMeta(metaCache, target, signal);
    const doc = await getApi().getDocument(target, id, { signal });
    const title = recordTitle(targetMeta, doc) ?? id;
    labelCache.set(id, { label: title, at: now });
    return title;
  } catch {
    if (signal.aborted) return null;
    labelCache.set(id, { label: null, at: now });
    return null;
  }
}
