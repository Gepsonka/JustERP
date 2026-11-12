import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import type { TenantMembership } from "@justerp/engine";
import { getApi } from "./api.js";

/** Shared `session/tenants` query key (tenant switcher + shell company resolution). */
export const sessionTenantsKey = ["session", "tenants"] as const;

/**
 * The caller's tenant memberships (issue #109): backs the tenant
 * switcher and resolves the company theme/brand layer in `AppShell`.
 * One shared hook so both mount points reuse a single cached request
 * instead of firing the same boot call twice.
 */
export function useTenantMemberships(): UseQueryResult<TenantMembership[], unknown> {
  return useQuery({
    queryKey: sessionTenantsKey,
    queryFn: () => getApi().listTenants(),
    retry: false,
    staleTime: 30_000,
  });
}
