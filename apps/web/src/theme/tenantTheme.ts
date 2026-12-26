import { ApiError, useSessionStore, type TenantTheme } from "@justerp/engine";
import { useEffect } from "react";
import { getApi } from "../app/api.js";
import { syncThemeColor } from "./themeColor.js";

/**
 * Tenant theme loader (issue 109, `ARCHITECTURE.md` §17.7).
 *
 * Exactly one `<style id="justerp-tenant-theme">` carries the tenant
 * CSS and `<html data-brand>` scopes it; the built-in `theme.css` stays
 * untouched underneath. The last fetched CSS is cached in
 * `localStorage` keyed by tenant (plus ETag) so a reload paints the
 * tenant theme before the API answers — the same element id is shared
 * with the pre-paint inline script in `index.html`.
 */
export const TENANT_THEME_STYLE_ID = "justerp-tenant-theme";

export interface CachedTenantTheme {
  css: string;
  etag: string;
  brand: string | null;
}

function cacheKey(tenantId: string, companyId?: string | null): string {
  return companyId == null || companyId === ""
    ? `justerp-tenant-theme:${tenantId}`
    : `justerp-tenant-theme:${tenantId}:${companyId}`;
}

/** Last signed-in tenant, so the pre-paint script finds the right cache. */
export function readLastTenant(): string | null {
  try {
    return window.localStorage.getItem("justerp-last-tenant");
  } catch {
    return null;
  }
}

function writeLastTenant(tenantId: string): void {
  try {
    window.localStorage.setItem("justerp-last-tenant", tenantId);
  } catch {
    // Private browsing: the session still applies, just not the cache.
  }
}

/** Last signed-in company for a tenant, so the pre-paint script finds the company cache. */
export function readLastCompany(tenantId: string): string | null {
  try {
    return window.localStorage.getItem(`justerp-last-company:${tenantId}`);
  } catch {
    return null;
  }
}

export function writeLastCompany(tenantId: string, companyId: string | null): void {
  try {
    if (companyId === null) window.localStorage.removeItem(`justerp-last-company:${tenantId}`);
    else window.localStorage.setItem(`justerp-last-company:${tenantId}`, companyId);
  } catch {
    // Private browsing: the session still applies, just not the cache.
  }
}

/** Cached CSS for a tenant (and company), or null when nothing (valid) was stored. */
export function readCachedTheme(
  tenantId: string,
  companyId?: string | null,
): CachedTenantTheme | null {
  try {
    const raw = window.localStorage.getItem(cacheKey(tenantId, companyId));
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) return null;
    const record = parsed as Record<string, unknown>;
    if (typeof record.css !== "string" || typeof record.etag !== "string") return null;
    const brand = record.brand;
    if (brand !== null && typeof brand !== "string") return null;
    return { css: record.css, etag: record.etag, brand };
  } catch {
    return null;
  }
}

/** Cache one tenant's (or company's) compiled CSS under its ETag. Never throws. */
export function writeCachedTheme(
  tenantId: string,
  cached: CachedTenantTheme,
  companyId?: string | null,
): void {
  try {
    window.localStorage.setItem(cacheKey(tenantId, companyId), JSON.stringify(cached));
  } catch {
    // Quota or private browsing: skip the cache, keep the session style.
  }
}

/**
 * Inject the tenant CSS into the single managed `<style>` and scope it
 * with `<html data-brand>` (`null` clears the brand back to the
 * built-in theme). The CSS always comes from the server compiler or the
 * local cache — both built from validated tokens only — never from raw
 * user input, so injection cannot reach the stylesheet.
 */
export function applyTenantTheme(css: string, brand: string | null): void {
  let element = document.getElementById(TENANT_THEME_STYLE_ID);
  if (element === null) {
    element = document.createElement("style");
    element.id = TENANT_THEME_STYLE_ID;
    document.head.appendChild(element);
  }
  element.textContent = css;
  if (brand === null) {
    delete document.documentElement.dataset.brand;
  } else {
    document.documentElement.dataset.brand = brand;
  }
  syncThemeColor();
}

/** Brand id for a theme response: the built-in theme carries no brand. */
export function brandForTheme(theme: TenantTheme): string | null {
  return theme.id === "justerp" ? null : theme.id;
}

/**
 * Load the active tenant's theme and keep it applied. `companyId` is the
 * caller's company (their default unless the shell picks another):
 * `undefined` means the company is not known yet, and the effect waits
 * instead of flashing the tenant theme first and firing an extra
 * request. With one set the loader fetches the company's effective
 * theme — the company layer merged over the tenant theme — under a
 * company-scoped cache key. A stale or deleted company answers 404, and
 * the loader falls back to the tenant theme (never the built-in one
 * with no tenant brand). The cached CSS (if any) paints synchronously
 * on tenant/company change; the ETag fetch then reconciles. A failed
 * fetch keeps the cache — a theme must never break boot. Tenant Admins
 * editing the theme revalidate through the editor's own query; this hook
 * only moves the ETag forward.
 */
export function useTenantTheme(companyId?: string | null): void {
  const tenantId = useSessionStore((state) => state.tenantId);
  useEffect(() => {
    if (tenantId === null || companyId === undefined) return;
    const company = companyId;
    let cancelled = false;
    writeLastTenant(tenantId);
    writeLastCompany(tenantId, company);
    const cached = readCachedTheme(tenantId, company);
    // Interim paint while the scope's own fetch resolves: the company
    // cache, else the tenant cache (the company layer always extends the
    // tenant theme, so the tenant CSS is the closest correct preview and
    // avoids flashing the built-in theme for one request).
    const interim = cached ?? (company === null ? null : readCachedTheme(tenantId, null));
    if (interim !== null) {
      applyTenantTheme(interim.css, interim.brand);
    } else {
      applyTenantTheme("", null);
    }
    // Silent 401s (issue #109): a stale token here must degrade to the
    // cached or built-in theme, never bounce the shell. The
    // session-owning queries keep the loud default.
    const silent = { silentUnauthorized: true } as const;
    const fetched =
      company === null
        ? getApi().getTheme({ etag: cached?.etag ?? null, ...silent })
        : getApi()
            .getCompanyTheme(company, { etag: cached?.etag ?? null, ...silent })
            .catch((caught: unknown) => {
              if (caught instanceof ApiError && caught.status === 404) {
                // Stale or deleted company: resolve the tenant theme
                // instead of dropping to the built-in one.
                return getApi().getTheme({ etag: null });
              }
              throw caught;
            });
    void fetched
      .then((result) => {
        if (cancelled || result.notModified) return;
        const brand = brandForTheme(result.data);
        applyTenantTheme(result.data.css, brand);
        writeCachedTheme(
          tenantId,
          {
            css: result.data.css,
            etag: result.etag ?? result.data.etag,
            brand,
          },
          company,
        );
      })
      .catch(() => {
        // Offline or 4xx: the cached (or built-in) theme stays in place.
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId, companyId]);
}
