import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX, ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import {
  IfFeature,
  defineFrontendModule,
  FrontendRegistry,
  frontendRegistry,
  parseFeaturesResponse,
  useFeature,
  useFeatureStore,
  useSessionStore,
} from "@justerp/engine";
import { useFeaturesQuery } from "./features.js";
import { server } from "../test/msw/server.js";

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

afterEach(() => {
  cleanup();
  useFeatureStore.getState().reset();
  frontendRegistry.setAvailableFeatures(null);
  frontendRegistry.setEnabledModules(null);
  useSessionStore.getState().clearSession();
});

describe("parseFeaturesResponse", () => {
  it("parses verdicts with optional provider and reason", () => {
    const parsed = parseFeaturesResponse({
      features: [
        { id: "post.send", available: true, provider: "courier", reason: null },
        { id: "views.kanban", available: true },
      ],
    });

    expect(parsed.features).toHaveLength(2);
    expect(parsed.features[0]).toMatchObject({ id: "post.send", available: true });
  });

  it("rejects an invalid shape instead of gating everything off", () => {
    expect(() => parseFeaturesResponse({ features: [{ id: "post.send" }] })).toThrow(
      /Invalid features response/,
    );
  });
});

describe("useFeature", () => {
  it("reads unknown while the verdicts load (hidden, not broken)", () => {
    const { result } = renderHook(() => useFeature("post.send"));

    expect(result.current).toEqual({ available: false, isLoading: true });
  });

  it("reads the store once the verdicts arrive", () => {
    useFeatureStore.getState().setAvailableIds(["post.send"]);

    const { result } = renderHook(() => useFeature("post.send"));
    expect(result.current).toEqual({ available: true, isLoading: false });

    const { result: missing } = renderHook(() => useFeature("post.tracking"));
    expect(missing.current).toEqual({ available: false, isLoading: false });
  });
});

describe("<IfFeature>", () => {
  it("renders children when the feature is available", () => {
    useFeatureStore.getState().setAvailableIds(["post.send"]);

    render(
      <IfFeature id="post.send">
        <button type="button">Send</button>
      </IfFeature>,
    );
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("hides children when the feature is unavailable or still loading", () => {
    useFeatureStore.getState().setAvailableIds(["other.feature"]);
    const { container, rerender } = render(
      <IfFeature id="post.send">
        <button type="button">Send</button>
      </IfFeature>,
    );
    expect(container).toBeEmptyDOMElement();

    useFeatureStore.getState().reset();
    rerender(
      <IfFeature id="post.send">
        <button type="button">Send</button>
      </IfFeature>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe("registry feature gating", () => {
  function gatedRegistry(): FrontendRegistry {
    const registry = new FrontendRegistry();
    registry.registerModule(
      defineFrontendModule({
        name: "courier",
        routes: [
          {
            path: "/send",
            component: () => null,
            feature: "post.send",
          },
        ],
        actions: [
          {
            entity: "shop.Order",
            label: "Send",
            placement: "form.menu",
            run: () => undefined,
            feature: "post.send",
          },
        ],
        navigation: [
          { section: "Shop", label: "Send", path: "/send", feature: "post.send" },
          { section: "Shop", label: "Orders", path: "/orders" },
        ],
      }),
    );
    return registry;
  }

  it("keeps everything while no verdicts arrived", () => {
    const registry = gatedRegistry();

    expect(registry.getRoutes()).toHaveLength(1);
    expect(registry.getActions()).toHaveLength(1);
    expect(registry.getNavigation()).toHaveLength(2);
  });

  it("hides feature-gated contributions when the feature is off", () => {
    const registry = gatedRegistry();
    registry.setAvailableFeatures(["other.feature"]);

    expect(registry.getRoutes()).toHaveLength(0);
    expect(registry.getActions()).toHaveLength(0);
    expect(registry.getNavigation()).toEqual([
      { section: "Shop", label: "Orders", path: "/orders" },
    ]);
  });

  it("shows gated contributions when the feature is on", () => {
    const registry = gatedRegistry();
    registry.setAvailableFeatures(["post.send"]);

    expect(registry.getRoutes()).toHaveLength(1);
    expect(registry.getActions()).toHaveLength(1);
    expect(registry.getNavigation()).toHaveLength(2);
  });
});

describe("useFeaturesQuery", () => {
  it("writes the store and the registry filter from the endpoint", async () => {
    server.use(
      http.get("/api/v1/meta/features", () => {
        return HttpResponse.json({
          features: [
            { id: "post.send", available: true, provider: "courier" },
            { id: "post.tracking", available: false, provider: "courier", reason: "off" },
          ],
        });
      }),
    );
    const { result } = renderHook(() => useFeaturesQuery(), {
      wrapper: hookWrapper(freshClient()),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(useFeatureStore.getState().availableIds).toEqual(["post.send"]);
    expect(frontendRegistry.getAvailableFeatures()).toEqual(["post.send"]);
  });

  it("leaves dependent controls hidden when the endpoint errors", async () => {
    server.use(
      http.get("/api/v1/meta/features", () => {
        return HttpResponse.json({ title: "boom" }, { status: 500 });
      }),
    );
    const { result } = renderHook(() => useFeaturesQuery(), {
      wrapper: hookWrapper(freshClient()),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(useFeatureStore.getState().availableIds).toBeNull();
  });
});
