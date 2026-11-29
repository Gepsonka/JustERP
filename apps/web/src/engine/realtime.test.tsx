import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { JSX, ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { resourceKeys, settingsKeys, useSessionStore } from "@justerp/engine";
import { useDocumentList } from "./metadata.js";
import {
  applyRealtimeHint,
  useRealtimeInvalidation,
  type ChannelFactory,
  type RealtimeChannel,
} from "./realtime.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { customerMeta, customerRecords } from "../test/fixtures.js";

const ENTITY = "test.Customer";

function signedIn(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
}

/** Fake Broadcast channel: captures the change handler, tracks subscribe. */
function fakeFactory(captured: {
  handlers: Array<(payload: { payload: unknown }) => void>;
  names: string[];
  unsubscribed: number;
}): ChannelFactory {
  return (name: string) => {
    captured.names.push(name);
    const channel: RealtimeChannel = {
      on: (_type, _filter, callback) => {
        captured.handlers.push(callback);
        return channel;
      },
      subscribe: () => channel,
      unsubscribe: () => {
        captured.unsubscribed += 1;
      },
    };
    return channel;
  };
}

function countListRequests(): { count: number } {
  const state = { count: 0 };
  server.events.on("request:start", ({ request }) => {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === `/api/v1/resource/${ENTITY}`) {
      state.count += 1;
    }
  });
  return state;
}

describe("applyRealtimeHint", () => {
  it("always invalidates the entity lists", () => {
    const invalidate = vi.fn();
    applyRealtimeHint(
      invalidate,
      { entity: ENTITY, id: "rec-1", version: 2, event: "upsert" },
      null,
    );
    expect(invalidate).toHaveBeenCalledWith(resourceKeys.lists(ENTITY));
    // Singleton settings documents live under their own key (issue 180).
    expect(invalidate).toHaveBeenCalledWith(settingsKeys.document(ENTITY));
    expect(invalidate).toHaveBeenCalledTimes(2);
  });

  it("also invalidates the open document when the hint targets it", () => {
    const invalidate = vi.fn();
    applyRealtimeHint(
      invalidate,
      { entity: ENTITY, id: "rec-1", version: 2, event: "upsert" },
      "rec-1",
    );
    expect(invalidate).toHaveBeenCalledWith(resourceKeys.lists(ENTITY));
    expect(invalidate).toHaveBeenCalledWith(resourceKeys.detail(ENTITY, "rec-1"));
  });

  it("leaves another open document alone", () => {
    const invalidate = vi.fn();
    applyRealtimeHint(
      invalidate,
      { entity: ENTITY, id: "rec-1", version: 2, event: "upsert" },
      "rec-9",
    );
    expect(invalidate).toHaveBeenCalledWith(resourceKeys.lists(ENTITY));
    expect(invalidate).toHaveBeenCalledWith(settingsKeys.document(ENTITY));
    expect(invalidate).toHaveBeenCalledTimes(2);
  });
});

describe("useRealtimeInvalidation", () => {
  it("subscribes to the tenant entity channel and refetches the list on a hint", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    signedIn();
    const captured = { handlers: [], names: [], unsubscribed: 0 } as {
      handlers: Array<(payload: { payload: unknown }) => void>;
      names: string[];
      unsubscribed: number;
    };
    const requests = countListRequests();
    const factory = fakeFactory(captured);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });

    function Wrapper({ children }: { children: ReactNode }): JSX.Element {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
    }
    const { unmount } = renderHook(
      () => {
        useRealtimeInvalidation({ entities: [ENTITY], channelFactory: factory });
        useDocumentList(ENTITY, {});
      },
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(requests.count).toBe(1));
    expect(captured.names).toEqual(["tenant:tenant-1:test.Customer"]);
    expect(captured.handlers).toHaveLength(1);

    captured.handlers[0]?.({
      payload: { entity: ENTITY, id: "rec-1", version: 2, event: "upsert" },
    });
    // The hint refetches through the API: the list route is hit again.
    await waitFor(() => expect(requests.count).toBe(2));

    unmount();
    expect(captured.unsubscribed).toBe(1);
  });

  it("ignores hints for other entities and malformed payloads", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    signedIn();
    const captured = { handlers: [], names: [], unsubscribed: 0 } as {
      handlers: Array<(payload: { payload: unknown }) => void>;
      names: string[];
      unsubscribed: number;
    };
    const requests = countListRequests();
    const factory = fakeFactory(captured);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    function Wrapper({ children }: { children: ReactNode }): JSX.Element {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
    }
    renderHook(
      () => {
        useRealtimeInvalidation({ entities: [ENTITY], channelFactory: factory });
        useDocumentList(ENTITY, {});
      },
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(requests.count).toBe(1));
    captured.handlers[0]?.({
      payload: { entity: "sales.Order", id: "o-1", version: 1, event: "upsert" },
    });
    captured.handlers[0]?.({ payload: { entity: ENTITY, id: "rec-1" } });
    captured.handlers[0]?.({ payload: "not a hint" });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(requests.count).toBe(1);
  });

  it("never writes hint payloads into the cache: refetch data comes from the API", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    signedIn();
    const captured = { handlers: [], names: [], unsubscribed: 0 } as {
      handlers: Array<(payload: { payload: unknown }) => void>;
      names: string[];
      unsubscribed: number;
    };
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    function Wrapper({ children }: { children: ReactNode }): JSX.Element {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
    }
    const requests = countListRequests();
    const factory = fakeFactory(captured);
    const { result } = renderHook(
      () => {
        useRealtimeInvalidation({ entities: [ENTITY], channelFactory: factory });
        return useDocumentList(ENTITY, {});
      },
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    // A compromised publisher stuffs a secret field into the hint payload.
    captured.handlers[0]?.({
      payload: {
        entity: ENTITY,
        id: "rec-1",
        version: 2,
        event: "upsert",
        injected_secret: "should-never-appear",
      },
    });
    // The hint refetches through the API — and the served records carry
    // no trace of the injected payload.
    await waitFor(() => expect(requests.count).toBe(2));
    await waitFor(() => expect(result.current.isFetching).toBe(false));
    expect(JSON.stringify(result.current.data)).not.toContain("should-never-appear");
  });

  it("opens one stream for several entities and routes each hint", () => {
    signedIn();
    const captured = { handlers: [], names: [], unsubscribed: 0 } as {
      handlers: Array<(payload: { payload: unknown }) => void>;
      names: string[];
      unsubscribed: number;
    };
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    function Wrapper({ children }: { children: ReactNode }): JSX.Element {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
    }
    renderHook(
      () => {
        useRealtimeInvalidation({
          entities: [ENTITY, "sales.Order"],
          channelFactory: fakeFactory(captured),
        });
      },
      { wrapper: Wrapper },
    );

    // One factory call carries both entities (one stream per tab).
    expect(captured.names).toEqual(["tenant:tenant-1:test.Customer,sales.Order"]);
    expect(captured.handlers).toHaveLength(1);
    captured.handlers[0]?.({
      payload: { entity: "sales.Order", id: "o-1", version: 1, event: "created" },
    });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: resourceKeys.lists("sales.Order") });
  });

  it("revalidates the subscribed lists after a reconnect", () => {
    signedIn();
    const captured = {
      handlers: [],
      names: [],
      unsubscribed: 0,
      reconnects: [],
    } as {
      handlers: Array<(payload: { payload: unknown }) => void>;
      names: string[];
      unsubscribed: number;
      reconnects: Array<() => void>;
    };
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    function Wrapper({ children }: { children: ReactNode }): JSX.Element {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
    }
    const factory: ChannelFactory = (name: string) => {
      captured.names.push(name);
      const channel: RealtimeChannel = {
        on: (_type, _filter, callback) => {
          captured.handlers.push(callback);
          return channel;
        },
        onReconnect: (callback) => {
          captured.reconnects.push(callback);
          return channel;
        },
        subscribe: () => channel,
        unsubscribe: () => {
          captured.unsubscribed += 1;
        },
      };
      return channel;
    };
    renderHook(
      () => {
        useRealtimeInvalidation({ entities: [ENTITY], channelFactory: factory });
      },
      { wrapper: Wrapper },
    );

    expect(captured.reconnects).toHaveLength(1);
    invalidate.mockClear();
    captured.reconnects[0]?.();
    // Lost hints are recovered by refetching the subscribed lists.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: resourceKeys.lists(ENTITY) });
  });
});
