import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSessionStore, type Branding, type CompanyBranding } from "@justerp/engine";
import { getApi } from "../app/api.js";

/**
 * Brand assets (issue 109, `ARCHITECTURE.md` §17.7): the tenant or
 * company logo for the app shell and the favicon for the browser tab.
 * Content URLs are same-origin API paths (the Vite dev proxy and
 * same-origin deployments need no extra config), so `<img>` and
 * `<link rel="icon">` use them directly. A failed fetch keeps the
 * name-based shell header and the default favicon — branding must
 * never break boot.
 */
export const FAVICON_LINK_ID = "justerp-favicon";

/** A branding response for either scope (tenant file or company-over-tenant). */
export type BrandingData = Branding | CompanyBranding;

function isCompanyBranding(data: BrandingData): data is CompanyBranding {
  return "company_id" in data;
}

/** Effective logo for a branding response (company file over tenant file). */
export function effectiveBrandLogo(data: BrandingData, companyId: string | null): string | null {
  if (companyId !== null && isCompanyBranding(data)) {
    return data.company.logo?.url ?? data.tenant.logo?.url ?? null;
  }
  return isCompanyBranding(data) ? null : (data.logo?.url ?? null);
}

/** Effective favicon, same fallback as the logo. */
export function effectiveBrandFavicon(data: BrandingData, companyId: string | null): string | null {
  if (companyId !== null && isCompanyBranding(data)) {
    return data.company.favicon?.url ?? data.tenant.favicon?.url ?? null;
  }
  return isCompanyBranding(data) ? null : (data.favicon?.url ?? null);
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
 * favicon applied. `companyId` is the caller's company; with one set
 * the company file wins and the tenant file is the fallback — the same
 * layering as company themes.
 */
export function useBranding(companyId?: string | null): { logoUrl: string | null } {
  const tenantId = useSessionStore((state) => state.tenantId);
  const company = companyId ?? null;
  const brandingQuery = useQuery<BrandingData>({
    queryKey: ["branding", tenantId, company ?? "tenant"],
    // Silent on 401 (issue #109): branding degrades to no logo or
    // favicon instead of bouncing the shell.
    queryFn: (): Promise<BrandingData> =>
      company === null
        ? getApi().getBranding({ silentUnauthorized: true })
        : getApi().getCompanyBranding(company, { silentUnauthorized: true }),
    enabled: tenantId !== null,
    retry: false,
    staleTime: 30_000,
  });
  const data = brandingQuery.data ?? null;
  useEffect(() => {
    if (data === null) return;
    applyFavicon(effectiveBrandFavicon(data, company));
  }, [data, company]);
  if (data === null) return { logoUrl: null };
  return { logoUrl: effectiveBrandLogo(data, company) };
}
