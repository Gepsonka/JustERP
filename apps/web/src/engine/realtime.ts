import { useEffect, useMemo } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  parseRealtimeHint,
  realtimeChannelName,
  resourceKeys,
  settingsKeys,
  useSessionStore,
  type RealtimeHint,
} from "@justerp/engine";
import { getSupabase } from "../app/supabaseClient.js";

/** Minimal Broadcast channel surface used by the invalidation hook. */
export interface RealtimeChannel {
  on: (
    type: string,
    filter: Record<string, string>,
    callback: (payload: { payload: unknown }) => void,
  ) => RealtimeChannel;
  subscribe: () => RealtimeChannel;
  unsubscribe: () => void;
}

/** Builds a Broadcast channel for a raw channel name. Injected in tests. */
export type ChannelFactory = (name: string) => RealtimeChannel;

/** Default factory over the shared Supabase client. */
export function supabaseChannelFactory(name: string): RealtimeChannel {
  const raw = getSupabase().channel(name);
  // Adapt the Supabase channel to the narrow surface the hook needs: the
  // client types carry overloads this file never uses, so delegate the
  // three methods explicitly instead of casting the whole object.
  const adapted: RealtimeChannel = {
    on: (type, filter, callback) => {
      raw.on(type as "broadcast", filter as { event: string }, callback);
      return adapted;
    },
    subscribe: () => {
      void raw.subscribe();
      return adapted;
    },
    unsubscribe: () => {
      void raw.unsubscribe();
    },
  };
  return adapted;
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
 * Subscribe to tenant-scoped Broadcast channels for the entities on screen
 * and treat messages as invalidation hints (`ARCHITECTURE.md` §17.3). Each
 * hint refetches through the API — never applied to the cache directly —
 * so role, field-level, record-rule and tenant filtering all still apply.
 */
export function useRealtimeInvalidation({
  entities,
  documentId = null,
  channelFactory = supabaseChannelFactory,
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
    const channels: RealtimeChannel[] = [];
    for (const entity of watched) {
      const name = realtimeChannelName(tenantId, entity);
      const channel = channelFactory(name)
        .on("broadcast", { event: "change" }, ({ payload }) => {
          const hint = parseRealtimeHint(payload);
          if (hint === null || hint.entity !== entity) return;
          applyRealtimeHint(
            (key) => void queryClient.invalidateQueries({ queryKey: key }),
            hint,
            documentId,
          );
        })
        .subscribe();
      channels.push(channel);
    }
    return () => {
      for (const channel of channels) channel.unsubscribe();
    };
  }, [tenantId, watched, documentId, channelFactory, queryClient]);
}
