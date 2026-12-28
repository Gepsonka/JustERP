import {
  featureKeys,
  frontendModulesKeys,
  isPlatformJobActive,
  isPlatformJobSucceeded,
  moduleKeys,
  navigationKeys,
  useSessionStore,
  useUiStore,
  type DisableResult,
  type EnableResult,
  type ModuleDetail,
  type ModulePlan,
  type ModuleSummary,
  type PlatformJob,
  type UninstallPreview,
} from "@justerp/engine";
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { getApi } from "../app/api.js";

/**
 * After a module changed, fetch again all that decides which pages the app has: the menu,
 * the modules installed at run time and the features (issue #624).
 */
function refreshPages(queryClient: QueryClient): void {
  for (const queryKey of [navigationKeys.all, frontendModulesKeys.all, featureKeys.all]) {
    // Cancelled first: a first answer still on its way would be waited for and taken, though
    // it tells of the modules as they were before.
    void queryClient
      .cancelQueries({ queryKey })
      .then(() => queryClient.invalidateQueries({ queryKey }));
  }
}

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
    queryFn: async ({ signal }): Promise<ModuleSummary[]> => getApi().listModules({ signal }),
  });
}

/** One module's manifest metadata plus per-tenant state. */
export function useModuleDetail(name: string) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: moduleKeys.detail(name),
    enabled: tenantId !== null && name.length > 0,
    queryFn: async ({ signal }): Promise<ModuleDetail> => getApi().getModule(name, { signal }),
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
      const extra = result.to_enable.length > 1 ? ` (${result.to_enable.length} modules)` : "";
      pushToast({ variant: "success", title: `${result.requested} enabled${extra}.` });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
      refreshPages(queryClient);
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
      const extra = result.to_disable.length > 1 ? ` (${result.to_disable.length} modules)` : "";
      pushToast({ variant: "success", title: `${result.target} disabled${extra}.` });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
      refreshPages(queryClient);
    },
    onError: (error: unknown) => {
      pushToast({
        variant: "error",
        title: error instanceof Error ? error.message : "Disabling failed.",
      });
    },
  });
}

/**
 * One platform module job with progress polling (issue #84): while
 * the job is `queued`/`running` the query refetches every second — the
 * job progress view — and stops on the terminal `succeeded`/`failed`
 * state. Platform-only: a tenant admin call fails with 403.
 */
export function usePlatformJob(jobId: string | null) {
  return useQuery<PlatformJob>({
    queryKey: [...moduleKeys.all, "platform-job", jobId ?? "none"],
    enabled: jobId !== null,
    refetchInterval: (query) => {
      const data = query.state.data;
      return data !== undefined && isPlatformJobActive(data) ? 1000 : false;
    },
    queryFn: async ({ signal }): Promise<PlatformJob> =>
      getApi().getPlatformJob(jobId ?? "", { signal }),
  });
}

interface PlatformLaunch {
  /** Fresh background job the launch call answered with (202). */
  job: PlatformJob;
}

function usePlatformLaunch(
  launch: (name: string) => Promise<PlatformJob>,
  startedTitle: (name: string) => string,
  failedTitle: string,
) {
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  return useMutation({
    mutationFn: async (name: string): Promise<PlatformLaunch> => ({
      job: await launch(name),
    }),
    onSuccess: (_result, name) => {
      // The start notification; the terminal result notification lands
      // once polling observes `succeeded`/`failed` (see job hooks).
      pushToast({ variant: "info", title: startedTitle(name) });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
    },
    onError: (error: unknown) => {
      pushToast({
        variant: "error",
        title: error instanceof Error ? error.message : failedTitle,
      });
    },
  });
}

/**
 * Toast the terminal result of a platform job (the result
 * notification): success refreshes the catalog plus the sidebar
 * navigation — install/upgrade/uninstall change what the sidebar
 * shows — while failure surfaces the job's error.
 */
export function usePlatformJobResult() {
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  return (job: PlatformJob): void => {
    if (isPlatformJobSucceeded(job)) {
      pushToast({ variant: "success", title: `${job.operation} ${job.module} succeeded.` });
      void queryClient.invalidateQueries({ queryKey: moduleKeys.all });
      refreshPages(queryClient);
    } else {
      pushToast({
        variant: "error",
        title: job.error ?? `${job.operation} ${job.module} failed.`,
      });
    }
  };
}

/** Install a module at database level as a background job (202). */
export function useInstallModule() {
  return usePlatformLaunch(
    (name) => getApi().installModule(name),
    (name) => `Install of ${name} started.`,
    "Install failed to start.",
  );
}

/** Upgrade a module at database level as a background job (202). */
export function useUpgradeModule() {
  return usePlatformLaunch(
    (name) => getApi().upgradeModule(name),
    (name) => `Upgrade of ${name} started.`,
    "Upgrade failed to start.",
  );
}

/** Uninstall a module at database level as a background job (202). */
export function useUninstallModule() {
  return usePlatformLaunch(
    (name) => getApi().uninstallModule(name),
    (name) => `Uninstall of ${name} started.`,
    "Uninstall failed to start.",
  );
}

export type { ModulePlan, PlatformJob, UninstallPreview };
