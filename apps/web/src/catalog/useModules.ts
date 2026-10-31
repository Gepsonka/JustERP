import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  moduleKeys,
  navigationKeys,
  useSessionStore,
  useUiStore,
  type DisableResult,
  type EnableResult,
  type ModuleDetail,
  type ModuleSummary,
} from "@justerp/engine";
import { getApi } from "../app/api.js";

/**
 * Apps catalog rows with per-tenant state (`GET /api/v1/modules`,
 * issue #84). Gated on sign-in like the metadata hooks; any tenant
 * member may read, the backend stays the authority for scoping.
 */
export function useModuleCatalog() {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: moduleKeys.list(),
    enabled: tenantId !== null,
    queryFn: async ({ signal }): Promise<ModuleSummary[]> =>
      getApi().listModules({ signal }),
  });
}

/** One module's manifest metadata plus per-tenant state. */
export function useModuleDetail(name: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: moduleKeys.detail(name),
    enabled: tenantId !== null && name.length > 0,
    queryFn: async ({ signal }): Promise<ModuleDetail> =>
      getApi().getModule(name, { signal }),
  });
}

/**
 * Enable a module (already confirmed, never a preview): toasts the
 * applied result, then refreshes the catalog and the sidebar navigation
 * — enabling changes what the sidebar shows.
 */
export function useEnableModule() {
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (name: string): Promise<EnableResult> => getApi().enableModule(name),
    onSuccess: (result) => {
      const extra =
        result.to_enable.length > 1
          ? ` (${result.to_enable.length} modules)`
          : "";
      pushToast({ variant: "success", title: `${result.requested} enabled${extra}.` });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
      void queryClient.invalidateQueries({ queryKey: navigationKeys.all });
    },
    onError: (error: unknown) => {
      pushToast({
        variant: "error",
        title: error instanceof Error ? error.message : "Enabling failed.",
      });
    },
  });
}

/**
 * Disable a module (already confirmed, `force` only after the user
 * accepted the previewed cascade): toasts, then refreshes the catalog
 * and the sidebar navigation.
 */
export function useDisableModule() {
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: (input: { name: string; force: boolean }): Promise<DisableResult> =>
      getApi().disableModule(input.name, { force: input.force }),
    onSuccess: (result) => {
      const extra =
        result.to_disable.length > 1
          ? ` (${result.to_disable.length} modules)`
          : "";
      pushToast({ variant: "success", title: `${result.target} disabled${extra}.` });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
      void queryClient.invalidateQueries({ queryKey: navigationKeys.all });
    },
    onError: (error: unknown) => {
      pushToast({
        variant: "error",
        title: error instanceof Error ? error.message : "Disabling failed.",
      });
    },
  });
}
