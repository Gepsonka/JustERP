import {
  ApiError,
  useSessionStore,
  type BrandAsset,
  type Branding,
  type CompanyBranding,
} from "@justerp/engine";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getApi } from "../app/api.js";
import { brandingKeys } from "./queryKeys.js";

/**
 * Brand assets (issue 109, `ARCHITECTURE.md` §17.7): the tenant or
 * company logo for the app shell and the favicon for the browser tab.
 *
 * `<img>` and `<link rel="icon">` cannot send an Authorization header,
 * and the content endpoints are bearer-only, so elements never point at
 * `/api/...` URLs: the bytes are fetched with the token and shown
 * through a blob URL (one per scope, kind and file version; superseded
 * versions are revoked). A failed fetch keeps the name-based shell
 * header and the default favicon — branding must never break boot.
 */
export const FAVICON_LINK_ID = "justerp-favicon";

/** A branding response for either scope (tenant file or company-over-tenant). */
export type BrandingData = Branding | CompanyBranding;

function isCompanyBranding(data: BrandingData): data is CompanyBranding {
  return "company_id" in data;
}

/** Effective logo asset for a branding response (company file over tenant file). */
export function effectiveBrandLogo(
  data: BrandingData,
  companyId: string | null,
): BrandAsset | null {
  if (companyId !== null && isCompanyBranding(data)) {
    return data.company.logo ?? data.tenant.logo ?? null;
  }
  return isCompanyBranding(data) ? null : (data.logo ?? null);
}

/** Effective favicon asset, same fallback as the logo. */
export function effectiveBrandFavicon(
  data: BrandingData,
  companyId: string | null,
): BrandAsset | null {
  if (companyId !== null && isCompanyBranding(data)) {
    return data.company.favicon ?? data.tenant.favicon ?? null;
  }
  return isCompanyBranding(data) ? null : (data.favicon ?? null);
}

/** Blob URLs minted from fetched brand bytes, keyed by owner + file version. */
const brandBlobUrls = new Map<string, string>();

/** Drop every cached blob URL (tests and sign-out). */
export function clearBrandBlobCache(): void {
  for (const url of brandBlobUrls.values()) {
    try {
      URL.revokeObjectURL(url);
    } catch {
      // Already revoked or never created: the map is the source of truth.
    }
  }
  brandBlobUrls.clear();
}

/**
 * Fetch one brand file with the token and expose it as a blob URL.
 * `ownerKey` scopes the cache (`tenant:<id>`, `company:<id>`, ...);
 * superseded versions for the same owner are revoked, so a re-upload
 * never leaks object URLs.
 */
export async function brandBlobUrl(
  asset: BrandAsset | null,
  ownerKey: string,
): Promise<string | null> {
  if (asset === null) return null;
  const key = `${ownerKey}|${asset.url}|${asset.updated_at}`;
  const hit = brandBlobUrls.get(key);
  if (hit !== undefined) return hit;
  const bytes = await getApi().fetchBrandAssetBytes(asset.url);
  if (typeof URL.createObjectURL !== "function") return null;
  const url = URL.createObjectURL(bytes);
  for (const [other, otherUrl] of brandBlobUrls) {
    if (other !== key && other.startsWith(`${ownerKey}|`)) {
      try {
        URL.revokeObjectURL(otherUrl);
      } catch {
        // Best effort: the entry is dropped either way.
      }
      brandBlobUrls.delete(other);
    }
  }
  brandBlobUrls.set(key, url);
  return url;
}

/** Point the favicon link at a brand file, or remove it (browser default). */
export function applyFavicon(url: string | null): void {
  let element = document.getElementById(FAVICON_LINK_ID) as HTMLLinkElement | null;
  if (url === null) {
    element?.remove();
    return;
  }
  if (element === null) {
    element = document.createElement("link");
    element.id = FAVICON_LINK_ID;
    element.rel = "icon";
    document.head.appendChild(element);
  }
  element.href = url;
}

/**
 * Load the active tenant's (or company's) brand assets and keep the
 * favicon applied. `companyId` is the caller's company; `undefined`
 * means it is not known yet and the hook waits instead of flashing the
 * tenant brand first. With one set the company file wins and the tenant
 * file is the fallback — the same layering as company themes. A stale
 * or deleted company answers 404 and falls back to the tenant files.
 */
export function useBranding(companyId?: string | null): { logoUrl: string | null } {
  const tenantId = useSessionStore((state) => state.tenantId);
  const company = companyId ?? null;
  const brandingQuery = useQuery<BrandingData>({
    queryKey: tenantId === null ? brandingKeys.all : brandingKeys.scope(tenantId, company),
    // Silent on 401 (issue #109): branding degrades to no logo or
    // favicon instead of bouncing the shell.
    queryFn: async (): Promise<BrandingData> => {
      const silent = { silentUnauthorized: true } as const;
      if (company === null) return getApi().getBranding(silent);
      try {
        return await getApi().getCompanyBranding(company, silent);
      } catch (caught) {
        if (caught instanceof ApiError && caught.status === 404) {
          return getApi().getBranding(silent);
        }
        throw caught;
      }
    },
    enabled: tenantId !== null && companyId !== undefined,
    retry: false,
    staleTime: 30_000,
  });
  const data = brandingQuery.data ?? null;
  // A 404 fallback serves tenant files under a company key: resolve the
  // company only when the response actually carries it.
  const resolvedCompany = data !== null && "company_id" in data ? company : null;
  const [blobs, setBlobs] = useState<{ logo: string | null; favicon: string | null }>({
    logo: null,
    favicon: null,
  });
  useEffect(() => {
    if (tenantId === null || data === null) {
      setBlobs({ logo: null, favicon: null });
      return;
    }
    const owner = `${tenantId}:${resolvedCompany ?? "tenant"}`;
    let cancelled = false;
    void Promise.all([
      brandBlobUrl(effectiveBrandLogo(data, resolvedCompany), `${owner}:logo`),
      brandBlobUrl(effectiveBrandFavicon(data, resolvedCompany), `${owner}:favicon`),
    ])
      .then(([logo, favicon]) => {
        if (!cancelled) setBlobs({ logo, favicon });
      })
      .catch(() => {
        if (!cancelled) setBlobs({ logo: null, favicon: null });
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId, company, data, resolvedCompany]);
  useEffect(() => {
    applyFavicon(blobs.favicon);
  }, [blobs.favicon]);
  return { logoUrl: blobs.logo };
}
