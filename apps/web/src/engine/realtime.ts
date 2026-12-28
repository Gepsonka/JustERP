import {
  parseRealtimeHint,
  resourceKeys,
  settingsKeys,
  TENANT_SUSPENDED,
  useSessionStore,
  type RealtimeHint,
} from "@justerp/engine";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { getAuthClient } from "../app/authClient.js";

/** Minimal live-hint channel surface used by the invalidation hook. */
export interface RealtimeChannel {
  /** Registers the callback invoked with each validated hint. */
  onHint: (callback: (hint: RealtimeHint) => void) => RealtimeChannel;
  /**
   * Registers a callback fired after every reconnect that follows a
   * successful connection (hints may have been lost while either side
   * reconnected). Optional: test doubles omit it and the hook skips
   * revalidation.
   */
  onReconnect?: (callback: () => void) => RealtimeChannel;
  subscribe: () => RealtimeChannel;
  unsubscribe: () => void;
}

/** Builds a live-hint channel for the subscribed entities. Injected in tests. */
export type ChannelFactory = (entities: readonly string[]) => RealtimeChannel;

export interface SseChannelOptions {
  /** Defaults to the global `fetch` (streaming read with an auth header). */
  fetchImpl?: (input: string, init?: RequestInit) => Promise<Response>;
  /** Defaults to the mirrored session token. */
  getToken?: () => string | null;
  /**
   * Refresh the session after a 401 and return the new access token.
   * Defaults to a fresh access token from the auth sidecar session.
   */
  refreshToken?: () => Promise<string | null>;
  /** Same-origin API base (the app proxies `/api`). Defaults to `""`. */
  baseUrl?: string;
  /** First reconnect delay. Defaults to 1000ms. */
  initialBackoffMs?: number;
  /** Reconnect delay cap. Defaults to 30000ms. */
  maxBackoffMs?: number;
}

async function isSuspended(refused: Response): Promise<boolean> {
  const body: unknown = await refused.json().catch(() => null);
  return (body as { type?: unknown } | null)?.type === TENANT_SUSPENDED;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

async function defaultRefreshToken(): Promise<string | null> {
  try {
    return (await getAuthClient().accessToken()).token;
  } catch {
    return null;
  }
}

/**
 * Server-sent events channel factory (`ARCHITECTURE.md` §17.3).
 *
 * Reads `GET /api/v1/realtime/stream?entity=<key>&entity=<key>...` with
 * `fetch` streaming so the `Authorization` header can be sent (`EventSource`
 * cannot set headers; the token never goes in the URL). Payloads are
 * validated as hints before delivery: SSE comments (heartbeats) and
 * malformed `data:` lines are dropped, as are hints for entities outside
 * the subscription. Network failures reconnect with exponential backoff;
 * a 401 refreshes the token at most once per failing round (a second
 * consecutive 401 backs off with the attempt counter kept, so a token the
 * API keeps rejecting never becomes a tight fetch + refresh loop);
 * 403/404 stop (the caller cannot read the entity), except for a suspended
 * tenant, which is asked again like one that does not answer. Every reconnect that
 * follows a successful connection fires the `onReconnect` callbacks so
 * the hook can revalidate what hints may have missed.
 */
export function createSseChannelFactory(options?: SseChannelOptions): ChannelFactory {
  const fetchImpl =
    options?.fetchImpl ?? ((input: string, init?: RequestInit) => fetch(input, init));
  const getToken = options?.getToken ?? (() => useSessionStore.getState().accessToken);
  const refreshToken = options?.refreshToken ?? defaultRefreshToken;
  const baseUrl = options?.baseUrl ?? "";
  const initialBackoffMs = options?.initialBackoffMs ?? 1000;
  const maxBackoffMs = options?.maxBackoffMs ?? 30000;

  return (entities: readonly string[]): RealtimeChannel => {
    const watched = [...new Set(entities.filter((entity) => entity !== ""))];
    const params = new URLSearchParams();
    for (const entity of watched) params.append("entity", entity);
    const url = `${baseUrl}/api/v1/realtime/stream?${params.toString()}`;
    let handler: ((hint: RealtimeHint) => void) | null = null;
    const reconnectHandlers: (() => void)[] = [];
    let stopped = false;
    let controller: AbortController | null = null;
    let attempt = 0;
    let hasConnected = false;
    let refreshedSinceBackoff = false;

    async function backoff(): Promise<void> {
      const delay = Math.min(initialBackoffMs * 2 ** attempt, maxBackoffMs);
      attempt += 1;
      refreshedSinceBackoff = false;
      await sleep(delay);
    }

    function emitPayload(raw: string): void {
      if (handler === null) return;
      let parsed: unknown = null;
      try {
        parsed = JSON.parse(raw) as unknown;
      } catch {
        return;
      }
      const hint = parseRealtimeHint(parsed);
      if (hint === null || !watched.includes(hint.entity)) return;
      handler(hint);
    }

    async function readBody(body: ReadableStream<Uint8Array> | null): Promise<void> {
      if (body === null) return;
      const reader = body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf("\n\n");
          while (boundary !== -1) {
            const block = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            for (const line of block.split("\n")) {
              if (line.startsWith("data:")) emitPayload(line.slice("data:".length).trim());
            }
            boundary = buffer.indexOf("\n\n");
          }
        }
      } finally {
        reader.releaseLock();
      }
    }

    async function run(): Promise<void> {
      let overrideToken: string | null = null;
      while (!stopped) {
        const token = overrideToken ?? getToken();
        overrideToken = null;
        controller = new AbortController();
        try {
          const response = await fetchImpl(url, {
            headers: {
              Accept: "text/event-stream",
              ...(token !== null && token !== "" ? { Authorization: `Bearer ${token}` } : {}),
            },
            signal: controller.signal,
          });
          if (response.status === 401) {
            if (!refreshedSinceBackoff) {
              overrideToken = await refreshToken();
              refreshedSinceBackoff = true;
              if (overrideToken !== null && overrideToken !== "") continue;
            }
            await backoff();
            continue;
          }
          // Hints come again once a suspended tenant is reopened.
          if (response.status === 403 && (await isSuspended(response))) {
            await backoff();
            continue;
          }
          if (response.status === 403 || response.status === 404) return;
          if (!response.ok) {
            await backoff();
            continue;
          }
          attempt = 0;
          refreshedSinceBackoff = false;
          if (hasConnected) {
            for (const fire of [...reconnectHandlers]) fire();
          }
          hasConnected = true;
          await readBody(response.body);
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- unsubscribe() flips `stopped` while this awaits
          if (stopped) return;
          await backoff();
        } catch {
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- unsubscribe() flips `stopped` while this awaits
          if (stopped) return;
          await backoff();
        }
      }
    }

    const channel: RealtimeChannel = {
      onHint: (callback) => {
        handler = callback;
        return channel;
      },
      onReconnect: (callback) => {
        reconnectHandlers.push(callback);
        return channel;
      },
      subscribe: () => {
        void run();
        return channel;
      },
      unsubscribe: () => {
        stopped = true;
        controller?.abort();
      },
    };
    return channel;
  };
}

/** Default factory over the API SSE stream. */
export function sseChannelFactory(entities: readonly string[]): RealtimeChannel {
  return createSseChannelFactory()(entities);
}

/**
 * Apply one validated hint to the query cache: every hint invalidates the
 * entity's list queries (a new/changed row may reorder any page), and a
 * hint for the open document invalidates its detail query too. Singleton
 * settings documents live under their own key (issue #180) so they are
 * invalidated alongside the resource keys. The
 * invalidation refetches through the API, so permission-filtered fields
 * stay hidden — the hint itself carries no field values.
 */
export function applyRealtimeHint(
  invalidate: (key: readonly unknown[]) => void,
  hint: RealtimeHint,
  openDocumentId: string | null,
): void {
  invalidate(resourceKeys.lists(hint.entity));
  invalidate(settingsKeys.document(hint.entity));
  if (openDocumentId !== null && hint.id === openDocumentId) {
    invalidate(resourceKeys.detail(hint.entity, hint.id));
  }
}

export interface RealtimeInvalidationOptions {
  /** Entities on screen (the list entity, or the form's entity). */
  entities: readonly string[];
  /** Open document id, if a form is showing one. */
  documentId?: string | null;
  /** Override the channel factory (tests). */
  channelFactory?: ChannelFactory;
}

/**
 * Subscribe to tenant-scoped live-hint channels for the entities on screen
 * and treat messages as invalidation hints (`ARCHITECTURE.md` §17.3). One
 * stream per tab carries every subscribed entity (HTTP/1.1 allows six
 * connections per origin, so one stream per entity would starve tabs);
 * the stream re-opens when the entity set changes. Each hint refetches
 * through the API — never applied to the cache directly — so role,
 * field-level, record-rule and tenant filtering all still apply. After a
 * reconnect the subscribed lists revalidate, since hints may have been
 * lost while either side reconnected.
 */
export function useRealtimeInvalidation({
  entities,
  documentId = null,
  channelFactory = sseChannelFactory,
}: RealtimeInvalidationOptions): void {
  const queryClient = useQueryClient();
  const tenantId = useSessionStore((state) => state.tenantId);
  // Callers pass inline literals (`entities: [entity]`), whose identity
  // changes every render. Key on content so the effect subscribes once
  // instead of churning unsubscribe/subscribe on every list re-render.
  const entitiesKey = entities.join(",");
  const watched = useMemo(
    () => [...new Set(entitiesKey.split(",").filter((entity) => entity !== ""))],
    [entitiesKey],
  );

  useEffect(() => {
    if (tenantId === null || watched.length === 0) return;
    const invalidateEntity = (entity: string): void => {
      void queryClient.invalidateQueries({ queryKey: resourceKeys.lists(entity) });
      void queryClient.invalidateQueries({ queryKey: settingsKeys.document(entity) });
    };
    const channel = channelFactory(watched);
    channel.onHint((hint) => {
      // The stream filters by subscription; this stays as a second gate
      // so a misbehaving factory can never invalidate other entities.
      if (!watched.includes(hint.entity)) return;
      applyRealtimeHint(
        (key) => void queryClient.invalidateQueries({ queryKey: key }),
        hint,
        documentId,
      );
    });
    channel.onReconnect?.(() => {
      for (const entity of watched) invalidateEntity(entity);
    });
    channel.subscribe();
    return () => channel.unsubscribe();
  }, [tenantId, watched, documentId, channelFactory, queryClient]);
}
