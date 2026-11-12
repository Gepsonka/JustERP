/**
 * Shared react-query keys for tenant theme and brand assets (issue 109).
 * One definition so the editor, the shell loader and invalidations can
 * never address different entries for the same data.
 */
const themeAll = ["tenant-theme"] as const;

export const themeKeys = {
  all: themeAll,
  /** Live theme fetched by the shell loader (`useTenantTheme`). */
  loader: (tenant: string, company: string | null) =>
    [...themeAll, "loader", tenant, company ?? "tenant"] as const,
  /** Editor theme document per scope. */
  editor: (scope: string) => [...themeAll, "editor", scope] as const,
  /** Editor companies for the scope picker. */
  editorCompanies: [...themeAll, "editor-companies"] as const,
  /** Tenant layer the company preview merges over. */
  editorTenant: [...themeAll, "editor-tenant"] as const,
  /** Editor brand assets per scope. */
  editorBranding: (scope: string) => [...themeAll, "editor-branding", scope] as const,
} as const;

const brandingAll = ["branding"] as const;

/** Brand assets read by the shell (`useBranding`). */
export const brandingKeys = {
  all: brandingAll,
  scope: (tenant: string, company: string | null) =>
    [...brandingAll, tenant, company ?? "tenant"] as const,
} as const;
