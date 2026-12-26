/**
 * Titles of linked records, for every place that shows a link: form fields,
 * the rows of a table, lists, boards and the activity feed.
 */
import {
  ApiError,
  recordTitle,
  type Document,
  type EntityMeta,
  type FieldDef,
} from "@justerp/engine";
import type { QueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";
import { entityMetaQuery } from "../engine/metadata.js";

/** Ids of one request; the list endpoint pages at 200 and URLs must stay short. */
const BATCH_SIZE = 100;

/** Where metadata is cached, and the language it is in. */
export interface MetaSource {
  queryClient: QueryClient;
  language: string;
}

/** The entity a `link` field points at. */
export function linkTarget(field: FieldDef): string | null {
  if (field.type !== "link") return null;
  if (typeof field.target === "string" && field.target !== "") return field.target;
  const raw: unknown = field.options?.target;
  return typeof raw === "string" && raw !== "" ? raw : null;
}

/** Metadata of a linked entity, from the same cache as the page's own. */
export async function targetMeta(target: string, source: MetaSource): Promise<EntityMeta> {
  const cached = await source.queryClient.query(
    entityMetaQuery(source.queryClient, target, source.language),
  );
  return cached.data;
}

/** What a linked record is called, `""` when it has no name: never its id. */
export function linkTitle(meta: EntityMeta, record: Record<string, unknown>): string {
  return recordTitle(meta, record as Document) ?? "";
}

/**
 * Titles by id, `""` for a record without one. The records come from the list
 * endpoint, so the server's read rules decide: an id the user may not see (or
 * that is gone) is left out.
 */
export async function fetchTitles(
  target: string,
  ids: string[],
  source: MetaSource,
  signal?: AbortSignal,
): Promise<Map<string, string>> {
  const chunks = Array.from({ length: Math.ceil(ids.length / BATCH_SIZE) }, (_, index) =>
    ids.slice(index * BATCH_SIZE, (index + 1) * BATCH_SIZE),
  );
  try {
    const [meta, ...pages] = await Promise.all([
      targetMeta(target, source),
      ...chunks.map((chunk) =>
        getApi().listDocuments(target, {
          filters: { field: "id", op: "in", value: chunk },
          limit: chunk.length,
          signal,
        }),
      ),
    ]);
    return new Map(
      pages.flatMap((page) =>
        page.items.flatMap((record) =>
          typeof record.id === "string" ? [[record.id, linkTitle(meta, record)]] : [],
        ),
      ) as [string, string][],
    );
  } catch (error) {
    // No right to read the entity at all, or its module is switched off.
    if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
      return new Map();
    }
    throw error;
  }
}

interface Batch {
  ids: Set<string>;
  titles: Promise<Map<string, string>>;
}

const batches = new Map<string, Batch>();

/**
 * Title of one link; `null` when the user may not see the record. What is
 * asked for in the same moment (two hundred rows showing up at once) goes out
 * as one request per entity. Answers are remembered by the widgets' own cache.
 */
export async function loadLinkTitle(
  target: string,
  id: string,
  source: MetaSource,
): Promise<string | null> {
  let batch = batches.get(target);
  if (batch === undefined) {
    const ids = new Set<string>();
    const titles = Promise.resolve().then(() => {
      batches.delete(target);
      return fetchTitles(target, [...ids], source);
    });
    batch = { ids, titles };
    batches.set(target, batch);
  }
  batch.ids.add(id);
  return (await batch.titles).get(id) ?? null;
}
