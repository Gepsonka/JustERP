import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { useSessionStore } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import {
  FAVICON_LINK_ID,
  applyFavicon,
  effectiveBrandFavicon,
  effectiveBrandLogo,
  useBranding,
} from "./branding.js";

const TENANT = "tenant-brand-1";

function signIn(): void {
  useSessionStore.getState().setSession({ tenantId: TENANT, userId: "user-1" });
}

const LOGO = {
  media_type: "image/png",
  byte_size: 8,
  updated_at: "2026-01-01T00:00:00Z",
  url: "/api/v1/meta/branding/logo/content",
};

beforeEach(() => {
  window.localStorage.clear();
  document.getElementById(FAVICON_LINK_ID)?.remove();
});

describe("effective brand assets", () => {
  it("prefers the company file over the tenant file", () => {
    const company = {
      company_id: "company-1",
      company: { logo: { ...LOGO, url: "/company-logo" }, favicon: null },
      tenant: { logo: LOGO, favicon: null },
    };
    expect(effectiveBrandLogo(company, "company-1")).toBe("/company-logo");
    expect(effectiveBrandLogo(company, null)).toBeNull();
    expect(effectiveBrandFavicon(company, "company-1")).toBeNull();
  });

  it("falls back to the tenant file", () => {
    const branding = { logo: LOGO, favicon: null };
    expect(effectiveBrandLogo(branding, null)).toBe(LOGO.url);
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

function wrapper({ children }: { children: ReactNode }): ReactNode {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("useBranding", () => {
  it("exposes the logo URL and applies the favicon", async () => {
    server.use(
      http.get("/api/v1/meta/branding", () =>
        HttpResponse.json({ logo: LOGO, favicon: { ...LOGO, url: "/favicon.png" } }),
      ),
    );
    signIn();

    const { result } = renderHook(() => useBranding(null), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toBe(LOGO.url));
    await waitFor(() =>
      expect(document.getElementById(FAVICON_LINK_ID)).not.toBeNull(),
    );
    expect(
      (document.getElementById(FAVICON_LINK_ID) as HTMLLinkElement).href,
    ).toContain("/favicon.png");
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
    );
    signIn();

    const { result } = renderHook(() => useBranding("company-1"), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toBe(LOGO.url));
  });

  it("keeps the shell logo empty when the fetch fails", async () => {
    server.use(http.get("/api/v1/meta/branding", () => new HttpResponse(null, { status: 500 })));
    signIn();

    const { result } = renderHook(() => useBranding(null), { wrapper });

    await waitFor(() => expect(result.current.logoUrl).toBeNull());
    expect(document.getElementById(FAVICON_LINK_ID)).toBeNull();
  });
});
