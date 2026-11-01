import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX, ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { useSessionStore } from "@justerp/engine";
import { useDocument, useDocumentList } from "./metadata.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { customerMeta, customerRecords } from "../test/fixtures.js";

const ENTITY = "test.Customer";
const DOC_ID = "rec-1";

function signedIn(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
}

function wrapperFor(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

function countDetailRequests(): { count: number } {
  const state = { count: 0 };
  server.events.on("request:start", ({ request }) => {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === `/api/v1/resource/${ENTITY}/${DOC_ID}`) {
      state.count += 1;
    }
  });
  return state;
}

describe("document refresh on revisit (issue #274)", () => {
  it("refetches the document on remount after a related change", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        records: customerRecords.map((record) =>
          record["id"] === DOC_ID ? { ...record, status: "To Receive" } : { ...record },
        ),
      }),
    );
    signedIn();
    // Production shell keeps queries fresh for 30s (`apps/web/src/main.tsx`):
    // a remount inside that window must still refetch the document.
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    const wrapper = wrapperFor(queryClient);
    const requests = countDetailRequests();

    const first = renderHook(() => useDocument(ENTITY, DOC_ID), { wrapper });
    await waitFor(() => expect(first.result.current.data?.["status"]).toBe("To Receive"));
    expect(requests.count).toBe(1);
    first.unmount();

    // A receipt completes the order through the API: the stored status moves
    // while the cached copy still says "To Receive".
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/${DOC_ID}`, () =>
        HttpResponse.json({
          id: DOC_ID,
          name: "CUST-00001",
          customer_name: "Acme",
          status: "Completed",
          version: 3,
        }),
      ),
    );

    // Navigating to the same URL again remounts with the same cache: the view
    // must refetch instead of showing the stale "To Receive".
    const second = renderHook(() => useDocument(ENTITY, DOC_ID), { wrapper });
    await waitFor(() => expect(second.result.current.data?.["status"]).toBe("Completed"));
    expect(requests.count).toBe(2);
    second.unmount();
  });

  it("refetches the list on remount after a related change", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        records: customerRecords.map((record) =>
          record["id"] === DOC_ID ? { ...record, status: "To Receive" } : { ...record },
        ),
      }),
    );
    signedIn();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    const wrapper = wrapperFor(queryClient);

    const first = renderHook(() => useDocumentList(ENTITY, {}), { wrapper });
    await waitFor(() => {
      const items = first.result.current.data?.items ?? [];
      expect(items.find((item) => item["id"] === DOC_ID)?.["status"]).toBe("To Receive");
    });
    first.unmount();

    server.use(
      http.get(`/api/v1/resource/${ENTITY}`, () =>
        HttpResponse.json({
          items: [
            {
              id: DOC_ID,
              name: "CUST-00001",
              customer_name: "Acme",
              status: "Completed",
              version: 3,
            },
          ],
          next_cursor: null,
        }),
      ),
    );

    const second = renderHook(() => useDocumentList(ENTITY, {}), { wrapper });
    await waitFor(() => {
      const items = second.result.current.data?.items ?? [];
      expect(items.find((item) => item["id"] === DOC_ID)?.["status"]).toBe("Completed");
    });
    second.unmount();
  });
});
