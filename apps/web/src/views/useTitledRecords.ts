import { resourceKeys, useI18n, type Document, type FieldDef } from "@justerp/engine";
import { linkTitleText, type FoundTitle } from "@justerp/ui";
import { useQueries, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { fetchTitles, linkTarget } from "./linkTitles.js";

const NO_TITLES: ReadonlyMap<string, string> = new Map();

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

type Titles = Map<string, string>;
interface TitleQuery {
  titles: Titles | undefined;
  failed: boolean;
}

const readQueries = (results: UseQueryResult<Titles>[]): TitleQuery[] =>
  results.map(({ data, isError }) => ({ titles: data, failed: isError }));

/**
 * The records with the titles of what they link to in place of the ids, ready
 * to be shown: lists, boards and calendars need no case of their own for links.
 * One request per linked entity, not one per record. {@link linkTitleText} says
 * what stands there while it runs, and for a record without a title to show.
 */
export function useTitledRecords(fields: FieldDef[], records: Document[]): Document[] {
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const wanted = useMemo(() => [...idsByTarget(fields, records)], [fields, records]);
  const answers = useQueries({
    queries: wanted.map(([target, ids]) => ({
      queryKey: [...resourceKeys.entity(target), "titles", ids],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        fetchTitles(target, ids, { queryClient, language }, signal),
    })),
    combine: readQueries,
  });
  // More records are one more request for all of them: the titles that are on
  // the screen stay there until it is answered.
  const [shown, setShown] = useState<ReadonlyMap<string, string>>(NO_TITLES);
  const answered = useMemo(
    () => new Map(answers.flatMap(({ titles }) => [...(titles ?? [])])),
    [answers],
  );
  const [seen, setSeen] = useState(answered);
  if (answered !== seen) {
    setSeen(answered);
    if (answers.every(({ titles }) => titles !== undefined)) setShown(answered);
  }
  return useMemo(() => {
    const queries = new Map(wanted.map(([target], index) => [target, answers[index]]));
    const find = (target: string, id: string): FoundTitle => {
      const { titles, failed = false } = queries.get(target) ?? {};
      if (titles !== undefined) return { title: titles.get(id) ?? null };
      const before = shown.get(id);
      if (before !== undefined) return { title: before };
      return failed ? "failed" : "loading";
    };
    const links = fields.flatMap((field) => {
      const target = linkTarget(field);
      return target === null ? [] : [{ name: field.name, target }];
    });
    if (links.length === 0) return records;
    return records.map((record) => {
      const named = links.flatMap(({ name, target }) => {
        const id: unknown = record[name];
        if (typeof id !== "string" || id === "") return [];
        return [[name, linkTitleText(t, find(target, id))] as const];
      });
      return { ...record, ...Object.fromEntries(named) };
    });
  }, [fields, records, wanted, answers, shown, t]);
}
