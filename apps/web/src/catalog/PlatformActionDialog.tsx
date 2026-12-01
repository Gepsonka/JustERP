import {
  ApiError,
  isPlatformJobActive,
  isPlatformJobSucceeded,
  useI18n,
  moduleKeys,
  type ModulePlan,
  type UninstallPreview,
} from "@justerp/engine";
import {
  Button,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Label,
  Skeleton,
} from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type JSX } from "react";
import { getApi } from "../app/api.js";
import {
  useInstallModule,
  usePlatformJob,
  usePlatformJobResult,
  useUninstallModule,
  useUpgradeModule,
} from "./useModules.js";

export type PlatformActionMode = "install" | "upgrade" | "uninstall";

interface PlatformActionDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: PlatformActionMode;
  moduleName: string;
  moduleTitle: string;
}

/**
 * Dependency-impact preview and confirmation for the platform-only
 * module operations install, upgrade and uninstall (issue #84). The
 * preview comes from the `?preview=true` platform endpoints and never
 * applies anything; confirming launches a background job (202) and the
 * dialog turns into a job progress view that polls until the terminal
 * `succeeded`/`failed` state. The terminal result also arrives as a
 * toast notification so closing the dialog early loses nothing.
 * Platform-only: a tenant admin call fails with 403, which the dialog
 * explains instead of retrying.
 */
export function PlatformActionDialog({
  open,
  onOpenChange,
  mode,
  moduleName,
  moduleTitle,
}: PlatformActionDialogProps): JSX.Element {
  const { t } = useI18n();
  const [jobId, setJobId] = useState<string | null>(null);
  const [uninstallAcknowledged, setUninstallAcknowledged] = useState(false);
  const notifiedJobId = useRef<string | null>(null);
  const installMutation = useInstallModule();
  const upgradeMutation = useUpgradeModule();
  const uninstallMutation = useUninstallModule();
  const notifyResult = usePlatformJobResult();

  const preview = useQuery<ModulePlan | UninstallPreview>({
    queryKey: [...moduleKeys.detail(moduleName), mode, "platform-preview"],
    enabled: open && moduleName.length > 0 && jobId === null,
    staleTime: 0,
    queryFn: (): Promise<ModulePlan | UninstallPreview> => {
      if (mode === "install") return getApi().previewInstall(moduleName);
      if (mode === "upgrade") return getApi().previewUpgrade(moduleName);
      return getApi().previewUninstall(moduleName);
    },
  });

  const job = usePlatformJob(open ? jobId : null);

  // A fresh preview (and a fresh job) for every opening.
  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setJobId(null);
      setUninstallAcknowledged(false);
      notifiedJobId.current = null;
      void preview.refetch();
    }
    // Refetch on open only; mode/name are fixed while open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // The result notification: exactly once per terminal job.
  useEffect(() => {
    const data = job.data;
    if (data !== undefined && !isPlatformJobActive(data) && notifiedJobId.current !== data.id) {
      notifiedJobId.current = data.id;
      notifyResult(data);
    }
    // Notify on the terminal transition only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data]);

  const copy =
    mode === "install"
      ? {
          title: t("catalog.dialog.install_title", { title: moduleTitle }),
          description: t("catalog.dialog.install_hint"),
          label: t("catalog.dialog.install_label", { title: moduleTitle }),
          confirm: t("catalog.dialog.install"),
          confirming: t("catalog.dialog.installing"),
          willDo: t("catalog.dialog.will_install"),
        }
      : mode === "upgrade"
        ? {
            title: t("catalog.dialog.upgrade_title", { title: moduleTitle }),
            description: t("catalog.dialog.upgrade_hint"),
            label: t("catalog.dialog.upgrade_label", { title: moduleTitle }),
            confirm: t("catalog.dialog.upgrade"),
            confirming: t("catalog.dialog.upgrading"),
            willDo: t("catalog.dialog.will_upgrade"),
          }
        : {
            title: t("catalog.dialog.uninstall_title", { title: moduleTitle }),
            description: t("catalog.dialog.uninstall_hint"),
            label: t("catalog.dialog.uninstall_label", { title: moduleTitle }),
            confirm: t("catalog.dialog.uninstall"),
            confirming: t("catalog.dialog.uninstalling"),
            willDo: t("catalog.dialog.will_uninstall"),
          };

  const launching =
    installMutation.isPending || upgradeMutation.isPending || uninstallMutation.isPending;
  const launchError = installMutation.error ?? upgradeMutation.error ?? uninstallMutation.error;

  const launch = (): void => {
    const onSuccess = (result: { job: { id: string } }): void => setJobId(result.job.id);
    if (mode === "install") installMutation.mutate(moduleName, { onSuccess });
    else if (mode === "upgrade") upgradeMutation.mutate(moduleName, { onSuccess });
    else uninstallMutation.mutate(moduleName, { onSuccess });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={copy.label}>
        <DialogHeader>
          <DialogTitle>{copy.title}</DialogTitle>
          <DialogDescription>{copy.description}</DialogDescription>
        </DialogHeader>
        {jobId === null ? (
          <PreviewBody
            mode={mode}
            moduleName={moduleName}
            moduleTitle={moduleTitle}
            preview={preview}
            uninstallAcknowledged={uninstallAcknowledged}
            onAcknowledge={setUninstallAcknowledged}
          />
        ) : (
          <JobBody jobId={jobId} />
        )}
        {launchError instanceof Error && jobId === null && (
          <p role="alert" className="text-sm text-destructive">
            {launchError.message}
          </p>
        )}
        <DialogFooter>
          {jobId === null ? (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={() => onOpenChange(false)}
                className="min-h-[44px]"
              >
                {t("access.common.cancel")}
              </Button>
              <ConfirmButton
                mode={mode}
                preview={preview}
                launching={launching}
                uninstallAcknowledged={uninstallAcknowledged}
                confirmLabel={launching ? copy.confirming : copy.confirm}
                onLaunch={launch}
              />
            </>
          ) : (
            <Button
              type="button"
              variant="outline"
              onClick={() => onOpenChange(false)}
              className="min-h-[44px]"
            >
              {t("catalog.dialog.job_close")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

interface PreviewProps {
  mode: PlatformActionMode;
  moduleName: string;
  moduleTitle: string;
  preview: ReturnType<typeof useQuery<ModulePlan | UninstallPreview>>;
  uninstallAcknowledged: boolean;
  onAcknowledge: (checked: boolean) => void;
}

function PreviewBody({
  mode,
  moduleName,
  moduleTitle,
  preview,
  uninstallAcknowledged,
  onAcknowledge,
}: PreviewProps): JSX.Element {
  const { t } = useI18n();

  if (preview.isPending) {
    return (
      <div
        className="flex flex-col gap-2"
        role="status"
        aria-label={t("catalog.dialog.loading_preview")}
      >
        <Skeleton className="h-5 w-full" />
        <Skeleton className="h-5 w-2/3" />
      </div>
    );
  }

  if (preview.isError) {
    const forbidden =
      preview.error instanceof ApiError && preview.error.isForbidden()
        ? t("catalog.detail.platform_forbidden")
        : null;
    return (
      <div role="alert" className="flex flex-col gap-2 text-sm">
        <p>
          {forbidden ??
            (preview.error instanceof Error
              ? preview.error.message
              : t("catalog.dialog.preview_failed"))}
        </p>
        <Button
          type="button"
          variant="outline"
          onClick={() => void preview.refetch()}
          className="min-h-[44px] self-start"
        >
          {t("access.common.retry")}
        </Button>
      </div>
    );
  }

  if (mode === "uninstall") {
    const data =
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      preview.data !== undefined && "dependents" in preview.data ? preview.data : null;
    const dependents = data?.dependents ?? [];
    const tenants = data?.enabled_tenants ?? [];
    return (
      <div className="text-sm">
        <p className="font-medium">{t("catalog.dialog.will_uninstall")}</p>
        <ul className="mt-1 list-disc space-y-1 ps-5">
          <li>
            <code>{moduleName}</code>
          </li>
        </ul>
        {dependents.length > 0 && (
          <div className="mt-3">
            <p className="font-medium">{t("catalog.dialog.dependents_blocking")}</p>
            <ul className="mt-1 list-disc space-y-1 ps-5">
              {dependents.map((name) => (
                <li key={name}>
                  <code>{name}</code>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="mt-3">
          <p className="font-medium">
            {t("catalog.dialog.enabled_tenants", { count: tenants.length })}
          </p>
          {tenants.length === 0 ? (
            <p className="mt-1 text-muted-foreground">{t("catalog.dialog.no_enabled_tenants")}</p>
          ) : (
            <ul className="mt-1 list-disc space-y-1 ps-5">
              {tenants.map((tenant) => (
                <li key={tenant}>
                  <code>{tenant}</code>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="mt-3 flex items-start gap-2 rounded-md border border-border p-3">
          <Checkbox
            id="module-uninstall-confirm"
            checked={uninstallAcknowledged}
            onCheckedChange={(checked) => onAcknowledge(checked === true)}
          />
          <Label htmlFor="module-uninstall-confirm">
            {t("catalog.dialog.uninstall_confirm_label", { title: moduleTitle })}
          </Label>
        </div>
      </div>
    );
  }

  const data =
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    preview.data !== undefined && "to_install" in preview.data ? preview.data : null;
  const toInstall = (data?.to_install ?? []).filter((name) => name !== moduleName);
  const alreadyInstalled = data?.already_installed ?? [];
  const pendingTotal = Object.values(data?.pending_migrations ?? {}).reduce(
    (sum, count) => sum + count,
    0,
  );
  return (
    <div className="text-sm">
      <p className="font-medium">
        {mode === "install" ? t("catalog.dialog.will_install") : t("catalog.dialog.will_upgrade")}
      </p>
      <ul className="mt-1 list-disc space-y-1 ps-5">
        {[moduleName, ...toInstall].map((name) => (
          <li key={name}>
            <code>{name}</code>
          </li>
        ))}
      </ul>
      {alreadyInstalled.length > 0 && (
        <p className="mt-2 text-muted-foreground">
          {t("catalog.dialog.already_installed", { modules: alreadyInstalled.join(", ") })}
        </p>
      )}
      {pendingTotal > 0 && (
        <p className="mt-2 text-muted-foreground">
          {t("catalog.dialog.pending_migrations", { count: pendingTotal })}
        </p>
      )}
    </div>
  );
}

interface ConfirmButtonProps {
  mode: PlatformActionMode;
  preview: ReturnType<typeof useQuery<ModulePlan | UninstallPreview>>;
  launching: boolean;
  uninstallAcknowledged: boolean;
  confirmLabel: string;
  onLaunch: () => void;
}

function ConfirmButton({
  mode,
  preview,
  launching,
  uninstallAcknowledged,
  confirmLabel,
  onLaunch,
}: ConfirmButtonProps): JSX.Element {
  const { t } = useI18n();
  if (mode !== "uninstall") {
    return (
      <Button
        type="button"
        disabled={preview.isPending || preview.isError || launching}
        onClick={onLaunch}
        className="min-h-[44px]"
      >
        {confirmLabel}
      </Button>
    );
  }
  const data = preview.data !== undefined && "dependents" in preview.data ? preview.data : null;
  // The backend refuses with 409 while installed dependents remain.
  const blocked = (data?.dependents ?? []).length > 0;
  return (
    <Button
      type="button"
      variant="destructive"
      disabled={
        preview.isPending || preview.isError || launching || blocked || !uninstallAcknowledged
      }
      title={blocked ? t("catalog.dialog.dependents_blocking") : undefined}
      onClick={onLaunch}
      className="min-h-[44px]"
    >
      {confirmLabel}
    </Button>
  );
}

function JobBody({ jobId }: { jobId: string }): JSX.Element {
  const { t } = useI18n();
  const job = usePlatformJob(jobId);

  if (job.isPending) {
    return (
      <div
        className="flex flex-col gap-2"
        role="status"
        aria-label={t("catalog.dialog.loading_preview")}
      >
        <Skeleton className="h-5 w-full" />
        <Skeleton className="h-5 w-2/3" />
      </div>
    );
  }

  if (job.isError) {
    return (
      <div role="alert" className="flex flex-col gap-2 text-sm">
        <p>{job.error instanceof Error ? job.error.message : t("catalog.dialog.preview_failed")}</p>
        <Button
          type="button"
          variant="outline"
          onClick={() => void job.refetch()}
          className="min-h-[44px] self-start"
        >
          {t("access.common.retry")}
        </Button>
      </div>
    );
  }

  const data = job.data;
  const active = isPlatformJobActive(data);
  const succeeded = isPlatformJobSucceeded(data);
  const detail = typeof data.progress.detail === "string" ? data.progress.detail : null;
  const step = typeof data.progress.step === "string" ? data.progress.step : null;
  const logLines = data.log.split("\n").filter((line) => line.length > 0);
  const tail = logLines.slice(-20);

  return (
    <div className="space-y-3 text-sm">
      <div
        role="status"
        aria-label={`${t("catalog.dialog.job_state")}: ${data.state}`}
        className="flex flex-wrap items-center gap-2"
      >
        <span className="font-medium">{t("catalog.dialog.job_state")}:</span>
        <span aria-hidden="true">{active ? "⏳" : succeeded ? "✅" : "❌"}</span>
        <code>{data.state}</code>
        {step !== null && <span className="text-muted-foreground">({step})</span>}
      </div>
      {active && (
        <>
          <progress className="h-2 w-full" aria-hidden="true" />
          <p className="text-muted-foreground">{t("catalog.dialog.job_running")}</p>
        </>
      )}
      {detail !== null && <p>{detail}</p>}
      {!active && (
        <p role={succeeded ? "status" : "alert"} className={succeeded ? "" : "text-destructive"}>
          {succeeded
            ? t("catalog.dialog.job_succeeded", {
                operation: data.operation,
                module: data.module,
              })
            : (data.error ??
              t("catalog.dialog.job_failed", {
                operation: data.operation,
                module: data.module,
              }))}
        </p>
      )}
      {tail.length > 0 && (
        <div>
          <p className="font-medium">{t("catalog.dialog.job_log")}</p>
          <pre className="mt-1 max-h-40 overflow-auto rounded-md border border-border bg-muted p-2 text-xs">
            {tail.join("\n")}
          </pre>
        </div>
      )}
    </div>
  );
}
