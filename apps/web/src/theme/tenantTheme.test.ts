import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { useSessionStore } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import {
  TENANT_THEME_STYLE_ID,
  applyTenantTheme,
  brandForTheme,
  readCachedTheme,
  useTenantTheme,
  writeCachedTheme,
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
    expect(brandForTheme({ id: "justerp", name: "J", override: null, css: "", etag: "" })).toBeNull();
    expect(
      brandForTheme({ id: "acme", name: "A", override: {}, css: "", etag: "" }),
    ).toBe("acme");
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

    renderHook(() => useTenantTheme());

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

    renderHook(() => useTenantTheme());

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

    renderHook(() => useTenantTheme());

    await waitFor(() => expect(styleElement()?.textContent).toBe(""));
    expect(document.documentElement.dataset.brand).toBeUndefined();
  });

  it("switches the applied theme when the tenant changes", async () => {
    writeCachedTheme("tenant-a", { css: ":root-a{}", etag: '"a"', brand: "a" });
    writeCachedTheme("tenant-b", { css: ":root-b{}", etag: '"b"', brand: "b" });
    server.use(
      http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 304 })),
    );
    useSessionStore.getState().setSession({ tenantId: "tenant-a", userId: "user-1" });

    const { rerender } = renderHook(() => useTenantTheme());
    expect(styleElement()?.textContent).toBe(":root-a{}");

    useSessionStore.getState().setSession({ tenantId: "tenant-b", userId: "user-1" });
    rerender();

    await waitFor(() => expect(styleElement()?.textContent).toBe(":root-b{}"));
    expect(document.documentElement.dataset.brand).toBe("b");
  });
});
