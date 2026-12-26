import { resourceKeys, useI18n, type Document, type FieldDef } from "@justerp/engine";
import { useQueries, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchTitles, linkTarget } from "./linkTitles.js";

/** Stored ids on screen by linked entity. */
function idsByTarget(fields: FieldDef[], records: Document[]): Map<string, string[]> {
  const found = new Map<string, Set<string>>();
  for (const field of fields) {
    const target = linkTarget(field);
    if (target === null) continue;
    const ids = found.get(target) ?? new Set<string>();
    for (const record of records) {
      const id: unknown = record[field.name];
      if (typeof id === "string" && id !== "") ids.add(id);
    }
    if (ids.size > 0) found.set(target, ids);
  }
  return new Map([...found].map(([target, ids]) => [target, [...ids].sort()]));
}

function mergeTitles(results: UseQueryResult<Map<string, string>>[]): {
  titles: Map<string, string>;
  pending: boolean;
} {
  return {
    titles: new Map(results.flatMap(({ data }) => [...(data ?? [])])),
    pending: results.some(({ isPending }) => isPending),
  };
}

/**
 * The records with the titles of what they link to in place of the ids, ready
 * to be shown: lists, boards and calendars need no case of their own for links.
 * One request per linked entity, not one per record. While it runs the text is
 * "…"; a record the user may not read is "Not available", never its id.
 */
export function useTitledRecords(fields: FieldDef[], records: Document[]): Document[] {
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const { titles, pending } = useQueries({
    queries: [...idsByTarget(fields, records)].map(([target, ids]) => ({
      queryKey: [...resourceKeys.entity(target), "titles", ids],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        fetchTitles(target, ids, { queryClient, language }, signal),
    })),
    combine: mergeTitles,
  });
  return useMemo(() => {
    const links = fields.filter((field) => linkTarget(field) !== null);
    if (links.length === 0) return records;
    const titleOf = (id: string): string => {
      const title = titles.get(id);
      if (title === undefined) return pending ? "…" : t("ui.link.unavailable");
      return title === "" ? t("ui.link.unnamed") : title;
    };
    return records.map((record) => {
      const shown = links.flatMap(({ name }) => {
        const id: unknown = record[name];
        return typeof id === "string" && id !== "" ? [[name, titleOf(id)] as const] : [];
      });
      return { ...record, ...Object.fromEntries(shown) };
    });
  }, [fields, records, titles, pending, t]);
}
