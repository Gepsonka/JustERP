import { recordTitle, resourceKeys } from "@justerp/engine";
import { useQueries } from "@tanstack/react-query";
import { getApi } from "../app/api.js";

export interface LinkColumn {
  target: string;
  /** Stored ids of the records on screen (duplicates allowed). */
  ids: string[];
}

/** Titles of the linked records, by id. Ids without a readable record are left out. */
async function fetchTitles(
  target: string,
  ids: string[],
  signal: AbortSignal,
): Promise<Record<string, string>> {
  const api = getApi();
  const [meta, page] = await Promise.all([
    api.getMeta(target, { signal }),
    api.listDocuments(target, {
      filters: { field: "id", op: "in", value: ids },
      limit: ids.length,
      signal,
    }),
  ]);
  const titles: Record<string, string> = {};
  for (const record of page.items) {
    const title = recordTitle(meta.data, record);
    if (typeof record.id === "string" && title !== null) titles[record.id] = title;
  }
  return titles;
}

/**
 * Titles for the links on one list page, one request per linked entity
 * (not one per row). `null` while loading; a record the user may not read
 * keeps its raw id, like the desktop table.
 */
export function useLinkTitles(columns: LinkColumn[]): (id: string) => string | null {
  const idsByTarget = new Map<string, Set<string>>();
  for (const { target, ids } of columns) {
    const known = idsByTarget.get(target) ?? new Set<string>();
    for (const id of ids) known.add(id);
    if (known.size > 0) idsByTarget.set(target, known);
  }
  const results = useQueries({
    queries: [...idsByTarget].map(([target, set]) => {
      const ids = [...set].sort();
      return {
        queryKey: [...resourceKeys.entity(target), "titles", ids] as const,
        queryFn: ({ signal }: { signal: AbortSignal }) => fetchTitles(target, ids, signal),
      };
    }),
  });
  const titles = new Map(results.flatMap((result) => Object.entries(result.data ?? {})));
  const pending = results.some((result) => result.isPending);
  return (id) => titles.get(id) ?? (pending ? null : id);
}
