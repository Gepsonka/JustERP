import {
  ApiError,
  metaKeys,
  resourceKeys,
  settingsKeys,
  useI18nOptional,
  useSessionStore,
  type CompiledView,
  type Document,
  type DocumentRights,
  type EntityMeta,
  type ListResponse,
} from "@justerp/engine";
import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";

/** Cached metadata plus the ETag that produced it. */
export interface CachedMeta {
  data: EntityMeta;
  etag: string | null;
}

/** Cached view layout plus the ETag that produced it. */
export interface CachedView {
  data: CompiledView;
  etag: string | null;
}

async function fetchCachedMeta(
  entity: string,
  previous: CachedMeta | undefined,
  signal: AbortSignal | undefined,
): Promise<CachedMeta> {
  const result = await getApi().getMeta(entity, { etag: previous?.etag ?? null, signal });
  if (result.notModified && previous !== undefined) return previous;
  return { data: result.data, etag: result.etag };
}

async function fetchCachedView(
  entity: string,
  viewType: string,
  previous: CachedView | undefined,
  signal: AbortSignal | undefined,
): Promise<CachedView | null> {
  try {
    const result = await getApi().getView(entity, viewType, {
      etag: previous?.etag ?? null,
      signal,
    });
    if (result.notModified && previous !== undefined) return previous;
    return { data: result.data, etag: result.etag };
  } catch (caught) {
    // Entities without a compiled view of this type (e.g. no views/*.yaml
    // shipped) render from a synthesized layout instead.
    if (caught instanceof ApiError && caught.isNotFound()) return null;
    throw caught;
  }
}

/** Query for an entity's metadata, for hooks and for code outside a component. */
export function entityMetaQuery(queryClient: QueryClient, entity: string, language: string) {
  const key = metaKeys.detail(entity, language);
  return {
    queryKey: key,
    staleTime: 30_000,
    queryFn: ({ signal }: { signal: AbortSignal }): Promise<CachedMeta> =>
      fetchCachedMeta(entity, queryClient.getQueryData<CachedMeta>(key), signal),
  };
}

/**
 * Compiled entity metadata, cached by ETag: `If-None-Match` goes out with
 * the stored tag and a 304 resolves to the cached copy (`ARCHITECTURE.md`
 * §17.1). Gated on sign-in so anonymous users never fetch metadata.
 */
export function useEntityMeta(entity: string) {
  const queryClient = useQueryClient();
  const tenantId = useSessionStore((state) => state.tenantId);
  const language = useI18nOptional()?.language ?? "en";
  return useQuery({
    ...entityMetaQuery(queryClient, entity, language),
    enabled: tenantId !== null && entity !== "",
  });
}

/** Compiled layout for one view type (`form`, `list`, ...), ETag-cached. */
export function useEntityView(entity: string, viewType: string) {
  const queryClient = useQueryClient();
  const tenantId = useSessionStore((state) => state.tenantId);
  const language = useI18nOptional()?.language ?? "en";
  const key = metaKeys.view(entity, viewType, language);
  return useQuery({
    queryKey: key,
    enabled: tenantId !== null && entity !== "" && viewType !== "",
    staleTime: 30_000,
    queryFn: ({ signal }): Promise<CachedView | null> =>
      fetchCachedView(entity, viewType, queryClient.getQueryData<CachedView>(key), signal),
  });
}

export interface DocumentListParams {
  filters?: Record<string, unknown>;
  orderBy?: string;
  limit?: number;
  cursor?: string | null;
}

/**
 * Revisit guarantee (issue 274): a related document's lifecycle action (a
 * receipt completing its order through raw SQL) changes rows without
 * touching this query's cache, so a remounted view refetches even inside
 * the shell's 30s stale window. Realtime hints cover already-open views.
 */
const REFETCH_ON_REVISIT = "always" as const;

/** Keyset page of documents, driven by the resource query keys. */
export function useDocumentList(entity: string, params: DocumentListParams = {}) {
  const tenantId = useSessionStore((state) => state.tenantId);
  const { filters, orderBy, limit, cursor } = params;
  return useQuery({
    queryKey: resourceKeys.list(entity, { filters, orderBy, limit, cursor: cursor ?? null }),
    enabled: tenantId !== null && entity !== "",
    refetchOnMount: REFETCH_ON_REVISIT,
    queryFn: ({ signal }): Promise<ListResponse> =>
      getApi().listDocuments(entity, {
        ...(filters === undefined ? {} : { filters }),
        ...(orderBy === undefined ? {} : { order_by: orderBy }),
        ...(limit === undefined ? {} : { limit }),
        ...(cursor === undefined || cursor === null ? {} : { cursor }),
        signal,
      }),
  });
}

/** One document by id. */
export function useDocument(entity: string, id: string | null) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: id === null ? resourceKeys.list(entity, {}) : resourceKeys.detail(entity, id),
    enabled: tenantId !== null && entity !== "" && id !== null,
    refetchOnMount: REFETCH_ON_REVISIT,
    queryFn: ({ signal }): Promise<Document> => {
      if (id === null) throw new Error("useDocument requires an id");
      return getApi().getDocument(entity, id, { signal });
    },
  });
}

/** How often an open form asks again for the rights that it did not get. */
const RIGHTS_AGAIN_MS = 10_000;

/**
 * What the caller may do with this record. Only the server knows: a share or a
 * record rule can change what the roles in the metadata allow. So without an
 * answer nothing is assumed, and it is asked again until there is one.
 */
export function useDocumentRights(entity: string, id: string | null) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery<DocumentRights>({
    queryKey: resourceKeys.rights(entity, id ?? ""),
    enabled: tenantId !== null && entity !== "" && id !== null,
    refetchOnMount: REFETCH_ON_REVISIT,
    refetchInterval: ({ state }) =>
      state.status === "error" && state.data === undefined ? RIGHTS_AGAIN_MS : false,
    queryFn: ({ signal }) => getApi().getDocumentRights(entity, id ?? "", { signal }),
  });
}

/**
 * The tenant's singleton settings document (issue #180): created lazily
 * from field defaults on first read, so the first load already resolves
 * with a document carrying `id` and `version`. Gated on sign-in like the
 * metadata hooks.
 */
export function useSettingsDocument(entity: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: settingsKeys.document(entity),
    enabled: tenantId !== null && entity !== "",
    queryFn: ({ signal }): Promise<Document> => getApi().getSettings(entity, { signal }),
  });
}
