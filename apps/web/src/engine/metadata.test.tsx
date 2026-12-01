import { I18nProvider, metaKeys, useI18n, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { JSX, ReactNode } from "react";
import { describe, expect, it } from "vitest";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { useDocument, useDocumentList, useEntityMeta, useEntityView } from "./metadata.js";

const ENTITY = "test.Customer";

function useBackend() {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords,
    }),
  );
}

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

function seenIfNoneMatch(): string[] {
  const seen: string[] = [];
  server.events.on("request:start", ({ request }) => {
    const header = request.headers.get("if-none-match");
    if (header !== null) {
      seen.push(`${request.method} ${new URL(request.url).pathname}: ${header}`);
    }
  });
  return seen;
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

describe("metadata hooks", () => {
  it("fetches entity metadata and caches the ETag", async () => {
    useBackend();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const { result } = renderHook(() => useEntityMeta(ENTITY), {
      wrapper: hookWrapper(queryClient),
    });

    await waitFor(() => {
      expect(result.current.data?.data.key).toBe(ENTITY);
    });
    const cached = queryClient.getQueryData<{ etag: string }>(metaKeys.detail(ENTITY, "en"));
    expect(cached?.etag).toBe('"1:abc"');
  });

  it("sends If-None-Match and keeps cached metadata on 304", async () => {
    useBackend();
    const sent = seenIfNoneMatch();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const { result } = renderHook(() => useEntityMeta(ENTITY), {
      wrapper: hookWrapper(queryClient),
    });
    await waitFor(() => {
      expect(result.current.data?.data.key).toBe(ENTITY);
    });
    // Force a refetch past the 30s hook staleTime: the stored ETag must go
    // out as If-None-Match and the 304 must resolve to the cached copy.
    await queryClient.invalidateQueries({ queryKey: metaKeys.detail(ENTITY, "en") });
    await waitFor(() => {
      expect(result.current.isFetching).toBe(false);
    });
    expect(result.current.data?.data.key).toBe(ENTITY);
    expect(sent.some((entry) => entry.includes("/api/v1/meta/"))).toBe(true);
  });

  it("returns null for a missing view so callers can synthesize a layout", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const { result } = renderHook(() => useEntityView(ENTITY, "form"), {
      wrapper: hookWrapper(queryClient),
    });

    await waitFor(() => {
      expect(result.current.isSuccess).toBe(true);
    });
    expect(result.current.data).toBeNull();
  });

  it("fetches a document and a list page with the cursor", async () => {
    useBackend();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const wrapper = hookWrapper(queryClient);

    const doc = renderHook(() => useDocument(ENTITY, "rec-1"), { wrapper });
    await waitFor(() => {
      expect(doc.result.current.data?.customer_name).toBe("Acme");
    });

    const list = renderHook(() => useDocumentList(ENTITY, { limit: 1 }), { wrapper });
    await waitFor(() => {
      expect(list.result.current.data?.items).toHaveLength(1);
    });
    expect(list.result.current.data?.next_cursor).toBe("1");

    const page2 = renderHook(() => useDocumentList(ENTITY, { limit: 1, cursor: "1" }), {
      wrapper,
    });
    await waitFor(() => {
      expect(page2.result.current.data?.items[0]?.customer_name).toBe("Globex");
    });
    expect(page2.result.current.data?.next_cursor).toBeNull();
  });

  it("surfaces document errors", async () => {
    useBackend();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const { result } = renderHook(() => useDocument(ENTITY, "missing"), {
      wrapper: hookWrapper(queryClient),
    });

    await waitFor(() => {
      expect(result.current.isError).toBe(true);
    });
  });
});

describe("metadata language scoping", () => {
  it("refetches entity metadata and the view when the app language changes", async () => {
    useBackend();
    const seen: string[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (url.pathname.startsWith(`/api/v1/meta/${ENTITY}`)) {
        seen.push(url.pathname);
      }
    });
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    const { result } = renderHook(
      () => ({ meta: useEntityMeta(ENTITY), view: useEntityView(ENTITY, "form") }),
      { wrapper: i18nHookWrapper(queryClient) },
    );
    await waitFor(() => {
      expect(result.current.meta.data?.data.key).toBe(ENTITY);
      expect(result.current.view.data?.data.key).toBe(`${ENTITY}.form`);
    });
    seen.length = 0;
    act(() => switchLanguage?.("hu"));
    await waitFor(() => {
      expect(seen).toContain(`/api/v1/meta/${ENTITY}`);
      expect(seen).toContain(`/api/v1/meta/${ENTITY}/views/form`);
    });
  });
});
