import { frontendRegistry, I18nProvider, useI18n, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX, ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { legacyEntityEntries, useNavigation } from "./navigation.js";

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

let switchLanguage: ((language: string) => void) | undefined;

function LanguageSwitch(): null {
  // eslint-disable-next-line react-hooks/globals -- test harness captures the hook setter for the test body
  switchLanguage = useI18n().setLanguage;
  return null;
}

function i18nHookWrapper(queryClient: QueryClient) {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  return function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLanguage="en" initialMessages={{}}>
          <LanguageSwitch />
          {children}
        </I18nProvider>
      </QueryClientProvider>
    );
  };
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
  it("keeps the kernel's own extensions on beside the enabled modules", async () => {
    server.use(
      ...fakeBackend(ENTITY, { meta: customerMeta, navigation: [], enabledModules: ["crm"] }),
    );
    const { result, unmount } = renderHook(() => useNavigation(), {
      wrapper: hookWrapper(freshClient()),
    });
    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(frontendRegistry.isEnabled("crm")).toBe(true);
    expect(frontendRegistry.isEnabled("core")).toBe(true);
    expect(frontendRegistry.isEnabled("webhooks")).toBe(false);
    unmount();
    frontendRegistry.setEnabledModules(null);
  });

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

describe("navigation language scoping", () => {
  it("refetches navigation when the app language changes", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        navigation: [{ section: "Sales", label: "Customers", path: "/app/test.Customer" }],
      }),
    );
    const seen: string[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (url.pathname === "/api/v1/meta/navigation") {
        seen.push(url.pathname);
      }
    });
    const { result } = renderHook(() => useNavigation(), {
      wrapper: i18nHookWrapper(freshClient()),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    seen.length = 0;
    act(() => switchLanguage?.("hu"));
    await waitFor(() => expect(seen).toContain("/api/v1/meta/navigation"));
  });
});
