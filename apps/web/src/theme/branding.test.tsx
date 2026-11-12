import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useSessionStore } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import {
  FAVICON_LINK_ID,
  applyFavicon,
  brandBlobUrl,
  clearBrandBlobCache,
  effectiveBrandFavicon,
  effectiveBrandLogo,
  useBranding,
} from "./branding.js";

const TENANT = "tenant-brand-1";

function signIn(): void {
  useSessionStore
    .getState()
    .setSession({ tenantId: TENANT, userId: "user-1", accessToken: "test-token" });
}

const LOGO = {
  media_type: "image/png",
  byte_size: 8,
  updated_at: "2026-01-01T00:00:00Z",
  url: "/api/v1/meta/branding/logo/content",
};

const PNG_BYTES = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);

function stubObjectUrls(): void {
  let counter = 0;
  const live = new Set<string>();
  vi.stubGlobal(
    "URL",
    Object.assign(URL, {
      createObjectURL: vi.fn(() => {
        counter += 1;
        const url = `blob:mock-${counter}`;
        live.add(url);
        return url;
      }),
      revokeObjectURL: vi.fn((url: string) => {
        live.delete(url);
      }),
    }),
  );
}

beforeEach(() => {
  window.localStorage.clear();
  document.getElementById(FAVICON_LINK_ID)?.remove();
  stubObjectUrls();
});

afterEach(() => {
  clearBrandBlobCache();
  vi.unstubAllGlobals();
});

describe("effective brand assets", () => {
  it("prefers the company file over the tenant file", () => {
    const company = {
      company_id: "company-1",
      company: { logo: { ...LOGO, url: "/company-logo" }, favicon: null },
      tenant: { logo: LOGO, favicon: null },
    };
    expect(effectiveBrandLogo(company, "company-1")).toEqual({ ...LOGO, url: "/company-logo" });
    expect(effectiveBrandLogo(company, null)).toBeNull();
    expect(effectiveBrandFavicon(company, "company-1")).toBeNull();
  });

  it("falls back to the tenant file", () => {
    const branding = { logo: LOGO, favicon: null };
    expect(effectiveBrandLogo(branding, null)).toEqual(LOGO);
    expect(effectiveBrandFavicon(branding, null)).toBeNull();
  });
});

describe("applyFavicon", () => {
  it("manages exactly one favicon link", () => {
    applyFavicon("/favicon.png");
    applyFavicon("/favicon.png");

    const links = document.querySelectorAll(`#${FAVICON_LINK_ID}`);
    expect(links).toHaveLength(1);
    expect((links[0] as HTMLLinkElement).href).toContain("/favicon.png");
    expect((links[0] as HTMLLinkElement).rel).toBe("icon");

    applyFavicon(null);
    expect(document.getElementById(FAVICON_LINK_ID)).toBeNull();
  });
});

describe("brandBlobUrl", () => {
  it("fetches bytes once per version and revokes superseded versions", async () => {
    signIn();
    const seen: string[] = [];
    server.use(
      http.get("/api/v1/meta/branding/logo/content", ({ request }) => {
        seen.push(request.headers.get("authorization") ?? "");
        return HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        });
      }),
    );

    const first = await brandBlobUrl(LOGO, "tenant-1:tenant:logo");
    expect(first).toBe("blob:mock-1");
    const cached = await brandBlobUrl(LOGO, "tenant-1:tenant:logo");
    expect(cached).toBe("blob:mock-1");
    expect(seen).toEqual(["Bearer test-token"]);

    const rotated = await brandBlobUrl(
      { ...LOGO, updated_at: "2026-02-01T00:00:00Z" },
      "tenant-1:tenant:logo",
    );
    expect(rotated).toBe("blob:mock-2");
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-1");
  });
});

function wrapper({ children }: { children: ReactNode }): ReactNode {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("useBranding", () => {
  it("exposes a blob logo URL and applies a blob favicon", async () => {
    server.use(
      http.get("/api/v1/meta/branding", () =>
        HttpResponse.json({ logo: LOGO, favicon: { ...LOGO, url: "/favicon.png" } }),
      ),
      http.get("/api/v1/meta/branding/logo/content", () =>
        HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        }),
      ),
      http.get("/favicon.png", () =>
        HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        }),
      ),
    );
    signIn();

    const { result } = renderHook(() => useBranding(null), { wrapper });

    // Blob URLs, never bearer-only /api URLs, reach the elements.
    await waitFor(() => expect(result.current.logoUrl).toBe("blob:mock-1"));
    await waitFor(() => expect(document.getElementById(FAVICON_LINK_ID)).not.toBeNull());
    const href = (document.getElementById(FAVICON_LINK_ID) as HTMLLinkElement).href;
    expect(href).toContain("blob:mock-");
    expect(href).not.toContain("/api/");
    expect(result.current.logoUrl).not.toContain("/api/");
  });

  it("resolves the company layer over the tenant file", async () => {
    server.use(
      http.get("/api/v1/meta/branding/companies/:id", () =>
        HttpResponse.json({
          company_id: "company-1",
          company: { logo: null, favicon: null },
          tenant: { logo: LOGO, favicon: null },
        }),
      ),
      http.get("/api/v1/meta/branding/logo/content", () =>
        HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        }),
      ),
    );
    signIn();

    const { result } = renderHook(() => useBranding("company-1"), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toContain("blob:mock-"));
  });

  it("keeps the shell logo empty when the fetch fails", async () => {
    server.use(http.get("/api/v1/meta/branding", () => new HttpResponse(null, { status: 500 })));
    signIn();

    const { result } = renderHook(() => useBranding(null), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toBeNull());
    expect(document.getElementById(FAVICON_LINK_ID)).toBeNull();
  });

  it("waits while the company is unknown instead of fetching", async () => {
    let calls = 0;
    server.use(
      http.get("/api/v1/meta/branding", () => {
        calls += 1;
        return HttpResponse.json({ logo: LOGO, favicon: null });
      }),
      http.get("/api/v1/meta/branding/logo/content", () =>
        HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        }),
      ),
    );
    signIn();

    const { result, rerender } = renderHook(({ company }) => useBranding(company), {
      wrapper,
      initialProps: { company: undefined as string | null | undefined },
    });
    expect(result.current.logoUrl).toBeNull();
    expect(calls).toBe(0);

    rerender({ company: null });
    await waitFor(() => expect(result.current.logoUrl).toBe("blob:mock-1"));
    expect(calls).toBe(1);
  });

  it("falls back to the tenant files when the company is gone", async () => {
    server.use(
      http.get("/api/v1/meta/branding/companies/:id", () =>
        HttpResponse.json({ title: "not found" }, { status: 404 }),
      ),
      http.get("/api/v1/meta/branding", () =>
        HttpResponse.json({ logo: LOGO, favicon: null }),
      ),
      http.get("/api/v1/meta/branding/logo/content", () =>
        HttpResponse.arrayBuffer(PNG_BYTES.buffer as ArrayBuffer, {
          headers: { "content-type": "image/png" },
        }),
      ),
    );
    signIn();

    const { result } = renderHook(() => useBranding("company-gone"), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toBe("blob:mock-1"));
  });
});
