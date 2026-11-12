import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, type Branding, type CompanyBranding } from "@justerp/engine";
import type { BrandAsset } from "@justerp/engine";
import { getApi } from "../app/api.js";
import { brandBlobUrl } from "./branding.js";
import { brandingKeys, themeKeys } from "./queryKeys.js";

export interface BrandAssetView {
  /** Stored file, if any (company file already preferred over the tenant file). */
  asset: BrandAsset | null;
  /** Blob URL for `<img>`, fetched with the token (never an `/api/` URL). */
  previewUrl: string | null;
  /** True when the company inherits this file from the tenant theme. */
  inherited: boolean;
}

interface BrandAssets {
  brandingQuery: ReturnType<typeof useQuery<Branding | CompanyBranding>>;
  logo: BrandAssetView;
  favicon: BrandAssetView;
  upload: (kind: "logo" | "favicon", file: File) => void;
  remove: (kind: "logo" | "favicon") => void;
  isBusy: boolean;
}

interface BrandAssetNotices {
  onSaved: () => void;
  onReset: () => void;
  onFailed: (message: string) => void;
}

/**
 * Brand assets for the theme editor (issue 109, §20): logo and favicon
 * per scope, with the tenant file as the company fallback. Uploads
 * replace the previous file; removing a company file restores the
 * tenant one. Previews are token-authenticated blob URLs, refreshed on
 * every upload.
 */
export function useBrandAssets(
  companyId: string | null,
  scopeKey: string,
  isAdmin: boolean,
  tenantId: string | null,
  notices: BrandAssetNotices,
): BrandAssets {
  const queryClient = useQueryClient();
  const brandingQuery = useQuery<Branding | CompanyBranding>({
    queryKey: themeKeys.editorBranding(scopeKey),
    queryFn: (): Promise<Branding | CompanyBranding> =>
      companyId === null ? getApi().getBranding() : getApi().getCompanyBranding(companyId),
    enabled: isAdmin,
    retry: false,
    staleTime: 30_000,
  });
  const brandingData = brandingQuery.data ?? null;
  const companyBranding =
    companyId !== null && brandingData !== null && "company_id" in brandingData
      ? brandingData
      : null;
  const tenantBranding =
    brandingData !== null && !("company_id" in brandingData) ? brandingData : null;

  const [logoPreview, setLogoPreview] = useState<string | null>(null);
  const [faviconPreview, setFaviconPreview] = useState<string | null>(null);

  const logoAsset =
    companyBranding !== null
      ? (companyBranding.company.logo ?? companyBranding.tenant.logo)
      : (tenantBranding?.logo ?? null);
  const faviconAsset =
    companyBranding !== null
      ? (companyBranding.company.favicon ?? companyBranding.tenant.favicon)
      : (tenantBranding?.favicon ?? null);

  useEffect(() => {
    if (tenantId === null) return;
    let cancelled = false;
    const owner = `${tenantId}:${companyId ?? "tenant"}`;
    void Promise.all([
      brandBlobUrl(logoAsset, `${owner}:logo`),
      brandBlobUrl(faviconAsset, `${owner}:favicon`),
    ])
      .then(([logo, favicon]) => {
        if (!cancelled) {
          setLogoPreview(logo);
          setFaviconPreview(favicon);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setLogoPreview(null);
          setFaviconPreview(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId, companyId, brandingData]);

  function refresh(): void {
    void queryClient.invalidateQueries({ queryKey: themeKeys.all });
    void queryClient.invalidateQueries({ queryKey: brandingKeys.all });
  }

  const assetMutation = useMutation({
    mutationFn: ({ kind, file }: { kind: "logo" | "favicon"; file: File }) =>
      companyId === null
        ? getApi().putBrandAsset(kind, file)
        : getApi().putCompanyBrandAsset(companyId, kind, file),
    onSuccess: () => {
      refresh();
      notices.onSaved();
    },
    onError: (error: unknown) => {
      notices.onFailed(error instanceof ApiError ? error.message : "save_failed");
    },
  });
  const assetRemoval = useMutation({
    mutationFn: (kind: "logo" | "favicon") =>
      companyId === null
        ? getApi().deleteBrandAsset(kind)
        : getApi().deleteCompanyBrandAsset(companyId, kind),
    onSuccess: () => {
      refresh();
      notices.onReset();
    },
    onError: (error: unknown) => {
      notices.onFailed(error instanceof ApiError ? error.message : "reset_failed");
    },
  });

  return {
    brandingQuery,
    logo: {
      asset: logoAsset,
      previewUrl: logoPreview,
      inherited:
        companyBranding !== null && logoAsset !== null && companyBranding.company.logo === null,
    },
    favicon: {
      asset: faviconAsset,
      previewUrl: faviconPreview,
      inherited:
        companyBranding !== null &&
        faviconAsset !== null &&
        companyBranding.company.favicon === null,
    },
    upload: (kind, file) => assetMutation.mutate({ kind, file }),
    remove: (kind) => assetRemoval.mutate(kind),
    isBusy: assetMutation.isPending || assetRemoval.isPending,
  };
}
