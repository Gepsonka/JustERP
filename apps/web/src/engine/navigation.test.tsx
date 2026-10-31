import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX, ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { useSessionStore } from "@justerp/engine";
import { legacyEntityEntries, useNavigation } from "./navigation.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { customerMeta } from "../test/fixtures.js";

const ENTITY = "test.Customer";

function hookWrapper(queryClient: QueryClient) {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  return function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

function freshClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
}

describe("legacyEntityEntries", () => {
  it("links every legacy entity under /app", () => {
    const entries = legacyEntityEntries();
    expect(entries.length).toBeGreaterThan(0);
    for (const entry of entries) {
      expect(entry.path.startsWith("/app/")).toBe(true);
      expect(entry.label.length).toBeGreaterThan(0);
    }
  });
});

describe("useNavigation", () => {
  it("groups endpoint entries into sections", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        navigation: [
          { section: "Sales", label: "Customers", path: "/app/test.Customer" },
          { section: "Sales", label: "Orders", path: "/app/sales.Order" },
        ],
      }),
    );
    const { result } = renderHook(() => useNavigation(), {
      wrapper: hookWrapper(freshClient()),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.source).toBe("api");
    expect(result.current.data?.sections).toHaveLength(1);
    expect(result.current.data?.sections[0]?.name).toBe("Sales");
    expect(result.current.data?.sections[0]?.items).toHaveLength(2);
  });

  it("falls back to the legacy entity list while the endpoint 404s", async () => {
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      http.get("/api/v1/meta/navigation", () => {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    const { result } = renderHook(() => useNavigation(), {
      wrapper: hookWrapper(freshClient()),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.source).toBe("registry");
    expect(result.current.data?.sections.map((section) => section.name)).toEqual(["Entities"]);
  });

  it("surfaces the 403 title instead of rendering an empty sidebar", async () => {
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      http.get("/api/v1/meta/navigation", () => {
        return HttpResponse.json(
          { title: "forbidden", details: { missing: "test.viewer" } },
          { status: 403 },
        );
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    const { result } = renderHook(() => useNavigation(), {
      wrapper: hookWrapper(freshClient()),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(String(result.current.error)).toContain("forbidden");
  });
});
