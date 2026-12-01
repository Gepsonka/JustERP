import { useSessionStore } from "@justerp/engine";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import {
  TENANT_THEME_STYLE_ID,
  applyTenantTheme,
  brandForTheme,
  readCachedTheme,
  readLastCompany,
  useTenantTheme,
  writeCachedTheme,
  writeLastCompany,
} from "./tenantTheme.js";

const TENANT = "tenant-theme-1";

function signIn(): void {
  useSessionStore.getState().setSession({ tenantId: TENANT, userId: "user-1" });
}

function styleElement(): HTMLStyleElement | null {
  return document.getElementById(TENANT_THEME_STYLE_ID) as HTMLStyleElement | null;
}

beforeEach(() => {
  window.localStorage.clear();
  styleElement()?.remove();
  delete document.documentElement.dataset.brand;
  delete document.documentElement.dataset.theme;
});

describe("applyTenantTheme", () => {
  it("injects exactly one style element and scopes data-brand", () => {
    applyTenantTheme(":root{}", "acme");
    applyTenantTheme(":root{}", "acme");

    expect(document.querySelectorAll(`#${TENANT_THEME_STYLE_ID}`)).toHaveLength(1);
    expect(styleElement()?.textContent).toBe(":root{}");
    expect(document.documentElement.dataset.brand).toBe("acme");
  });

  it("clears the brand back to the built-in theme", () => {
    applyTenantTheme(":root{}", "acme");
    applyTenantTheme("", null);

    expect(styleElement()?.textContent).toBe("");
    expect(document.documentElement.dataset.brand).toBeUndefined();
  });
});

describe("theme cache", () => {
  it("round-trips one tenant's CSS under its ETag", () => {
    expect(readCachedTheme(TENANT)).toBeNull();
    writeCachedTheme(TENANT, { css: ":root{}", etag: '"a"', brand: "acme" });

    expect(readCachedTheme(TENANT)).toEqual({ css: ":root{}", etag: '"a"', brand: "acme" });
    expect(readCachedTheme("other-tenant")).toBeNull();
  });

  it("rejects corrupt entries instead of injecting them", () => {
    window.localStorage.setItem(`justerp-tenant-theme:${TENANT}`, "not json{{{");
    expect(readCachedTheme(TENANT)).toBeNull();

    window.localStorage.setItem(
      `justerp-tenant-theme:${TENANT}`,
      JSON.stringify({ css: 42, etag: '"a"', brand: null }),
    );
    expect(readCachedTheme(TENANT)).toBeNull();
  });

  it("maps the built-in theme to no brand", () => {
    expect(
      brandForTheme({ id: "justerp", name: "J", override: null, css: "", etag: "" }),
    ).toBeNull();
    expect(brandForTheme({ id: "acme", name: "A", override: {}, css: "", etag: "" })).toBe("acme");
  });
});

describe("useTenantTheme", () => {
  it("paints the cached copy instantly, then reconciles by ETag", async () => {
    writeCachedTheme(TENANT, { css: ":root{--cached:1}", etag: '"v1"', brand: "acme" });
    let seenEtag: string | null = null;
    server.use(
      http.get("/api/v1/meta/theme", ({ request }) => {
        seenEtag = request.headers.get("if-none-match");
        return new HttpResponse(null, { status: 304 });
      }),
    );
    signIn();

    renderHook(() => useTenantTheme(null));

    // Cached CSS applies synchronously, before the network answers.
    expect(styleElement()?.textContent).toBe(":root{--cached:1}");
    expect(document.documentElement.dataset.brand).toBe("acme");
    await waitFor(() => expect(seenEtag).toBe('"v1"'));
    // 304 keeps the cache in place.
    expect(styleElement()?.textContent).toBe(":root{--cached:1}");
  });

  it("applies and caches a fresh theme when nothing is stored", async () => {
    server.use(
      http.get("/api/v1/meta/theme", () =>
        HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: { extends: "justerp" },
          css: ":root-fresh{}",
          etag: '"v2"',
        }),
      ),
    );
    signIn();

    renderHook(() => useTenantTheme(null));

    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-fresh{}"));
    expect(document.documentElement.dataset.brand).toBe("acme");
    expect(readCachedTheme(TENANT)).toEqual({
      css: ":root-fresh{}",
      etag: '"v2"',
      brand: "acme",
    });
    expect(window.localStorage.getItem("justerp-last-tenant")).toBe(TENANT);
  });

  it("keeps the built-in theme when the fetch fails", async () => {
    server.use(http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 500 })));
    signIn();

    renderHook(() => useTenantTheme(null));

    await waitFor(() => expect(styleElement()?.textContent).toBe(""));
    expect(document.documentElement.dataset.brand).toBeUndefined();
  });

  it("switches the applied theme when the tenant changes", async () => {
    writeCachedTheme("tenant-a", { css: ":root-a{}", etag: '"a"', brand: "a" });
    writeCachedTheme("tenant-b", { css: ":root-b{}", etag: '"b"', brand: "b" });
    server.use(http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 304 })));
    useSessionStore.getState().setSession({ tenantId: "tenant-a", userId: "user-1" });

    const { rerender } = renderHook(() => useTenantTheme(null));
    expect(styleElement()?.textContent).toBe(":root-a{}");

    useSessionStore.getState().setSession({ tenantId: "tenant-b", userId: "user-1" });
    rerender();

    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-b{}"));
    expect(document.documentElement.dataset.brand).toBe("b");
  });

  it("keeps tenant and company caches separate", () => {
    writeCachedTheme(TENANT, { css: ":root-tenant{}", etag: '"t"', brand: null });
    writeCachedTheme(
      TENANT,
      { css: ":root-company{}", etag: '"c"', brand: "acme-berlin" },
      "company-1",
    );

    expect(readCachedTheme(TENANT)).toEqual({ css: ":root-tenant{}", etag: '"t"', brand: null });
    expect(readCachedTheme(TENANT, "company-1")).toEqual({
      css: ":root-company{}",
      etag: '"c"',
      brand: "acme-berlin",
    });
    expect(readCachedTheme(TENANT, "company-2")).toBeNull();
  });

  it("remembers the last company per tenant", () => {
    expect(readLastCompany(TENANT)).toBeNull();
    writeLastCompany(TENANT, "company-1");
    expect(readLastCompany(TENANT)).toBe("company-1");
    writeLastCompany(TENANT, null);
    expect(readLastCompany(TENANT)).toBeNull();
  });

  it("fetches the company theme when a company is selected", async () => {
    writeCachedTheme(
      TENANT,
      { css: ":root-company{}", etag: '"c"', brand: "acme-berlin" },
      "company-1",
    );
    let seenEtag: string | null = null;
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", ({ request }) => {
        seenEtag = request.headers.get("if-none-match");
        return new HttpResponse(null, { status: 304 });
      }),
    );
    signIn();

    renderHook(() => useTenantTheme("company-1"));

    expect(styleElement()?.textContent).toBe(":root-company{}");
    expect(document.documentElement.dataset.brand).toBe("acme-berlin");
    await waitFor(() => expect(seenEtag).toBe('"c"'));
    expect(window.localStorage.getItem(`justerp-last-company:${TENANT}`)).toBe("company-1");
  });

  it("applies the tenant theme again when the company is cleared", async () => {
    writeCachedTheme(TENANT, { css: ":root-tenant{}", etag: '"t"', brand: null });
    server.use(http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 304 })));
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", () => new HttpResponse(null, { status: 304 })),
    );
    signIn();

    const initialProps: { company: string | null } = { company: "company-1" };
    const { rerender } = renderHook(({ company }) => useTenantTheme(company), { initialProps });
    rerender({ company: null });

    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-tenant{}"));
    expect(window.localStorage.getItem(`justerp-last-company:${TENANT}`)).toBeNull();
  });

  it("waits while the company is unknown instead of flashing the tenant theme", async () => {
    writeCachedTheme(TENANT, { css: ":root-tenant{}", etag: '"t"', brand: null });
    writeCachedTheme(
      TENANT,
      { css: ":root-company{}", etag: '"c"', brand: "acme-berlin" },
      "company-1",
    );
    let calls = 0;
    server.use(
      http.get("/api/v1/meta/theme", () => {
        calls += 1;
        return new HttpResponse(null, { status: 304 });
      }),
    );
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", () => {
        calls += 1;
        return new HttpResponse(null, { status: 304 });
      }),
    );
    signIn();

    // Unknown company: no paint, no request, no cache pointer.
    const { rerender } = renderHook(({ company }) => useTenantTheme(company), {
      initialProps: { company: undefined as string | null | undefined },
    });
    expect(styleElement()?.textContent ?? "").not.toBe(":root-tenant{}");
    expect(styleElement()?.textContent ?? "").not.toBe(":root-company{}");
    expect(calls).toBe(0);
    expect(window.localStorage.getItem(`justerp-last-company:${TENANT}`)).toBeNull();

    // Resolving to a company paints its cache and fetches once.
    rerender({ company: "company-1" });
    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-company{}"));
    expect(calls).toBe(1);
  });

  it("paints the tenant cache as interim while a company theme loads", async () => {
    // Company scope with no company cache: the tenant cache is the
    // closest correct preview (a company layer extends the tenant
    // theme), so the built-in theme never flashes for one request.
    writeCachedTheme(TENANT, { css: ":root::tenant-interim{}", etag: '"t"', brand: "acme" });
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: null,
          company_layer: null,
          company_id: "company-1",
          css: ":root-company-late{}",
          etag: '"c"',
        });
      }),
    );
    signIn();

    renderHook(() => useTenantTheme("company-1"));

    // Synchronous paint: the tenant cache, not the built-in theme.
    expect(styleElement()?.textContent).toBe(":root::tenant-interim{}");
    expect(document.documentElement.dataset.brand).toBe("acme");
    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-company-late{}"));
  });

  it("falls back to the tenant theme when the company is gone", async () => {
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", () => new HttpResponse(null, { status: 404 })),
    );
    server.use(
      http.get("/api/v1/meta/theme", () =>
        HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: { extends: "justerp" },
          css: ":root-tenant-fallback{}",
          etag: '"t2"',
        }),
      ),
    );
    signIn();

    renderHook(() => useTenantTheme("company-gone"));

    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-tenant-fallback{}"));
    expect(document.documentElement.dataset.brand).toBe("acme");
  });
});
