import {
  ApiError,
  useI18n,
  moduleKeys,
  type DisableResult,
  type EnableResult,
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
import { useEffect, useState, type JSX } from "react";
import { getApi } from "../app/api.js";
import { useDisableModule, useEnableModule } from "./useModules.js";

export type ModuleActionMode = "enable" | "disable";

interface ModuleActionDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: ModuleActionMode;
  moduleName: string;
  moduleTitle: string;
}

/**
 * Dependency-impact preview and confirmation for enabling or disabling
 * a module (issue #84). The preview comes from the `preview: true`
 * endpoints and never applies anything; confirming calls the apply
 * endpoints through the catalog mutations (which toast and refresh the
 * catalog plus the sidebar navigation). Disabling with enabled
 * dependents additionally needs the explicit acknowledgement checkbox,
 * applied as `force: true`.
 */
export function ModuleActionDialog({
  open,
  onOpenChange,
  mode,
  moduleName,
  moduleTitle,
}: ModuleActionDialogProps): JSX.Element {
  const { t } = useI18n();
  const [forceAcknowledged, setForceAcknowledged] = useState(false);
  const enableMutation = useEnableModule();
  const disableMutation = useDisableModule();

  const preview = useQuery<EnableResult | DisableResult>({
    queryKey: [...moduleKeys.detail(moduleName), mode, "preview"],
    enabled: open && moduleName.length > 0,
    staleTime: 0,
    queryFn: (): Promise<EnableResult | DisableResult> => {
      if (mode === "enable") return getApi().previewEnable(moduleName);
      return getApi().previewDisable(moduleName);
    },
  });

  // A fresh preview (and a fresh acknowledgement) for every opening.
  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setForceAcknowledged(false);
      void preview.refetch();
    }
    // Refetch on open only; mode/name are fixed while open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const applying = enableMutation.isPending || disableMutation.isPending;
  const applyError = mode === "enable" ? enableMutation.error : disableMutation.error;

  if (mode === "enable") {
    const data = preview.data !== undefined && "to_enable" in preview.data ? preview.data : null;
    const cascade = (data?.to_enable ?? []).filter((name) => name !== moduleName);
    return (
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent aria-label={t("catalog.dialog.enable_label", { title: moduleTitle })}>
          <DialogHeader>
            <DialogTitle>{t("catalog.dialog.enable_title", { title: moduleTitle })}</DialogTitle>
            <DialogDescription>{t("catalog.dialog.enable_hint")}</DialogDescription>
          </DialogHeader>
          {preview.isPending ? (
            <div
              className="flex flex-col gap-2"
              role="status"
              aria-label={t("catalog.dialog.loading_preview")}
            >
              <Skeleton className="h-5 w-full" />
              <Skeleton className="h-5 w-2/3" />
            </div>
          ) : preview.isError ? (
            <div role="alert" className="flex flex-col gap-2 text-sm">
              <p>
                {preview.error instanceof Error
                  ? preview.error.message
                  : t("catalog.dialog.preview_failed")}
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
          ) : (
            <div className="text-sm">
              <p className="font-medium">{t("catalog.dialog.will_enable")}</p>
              <ul className="mt-1 list-disc space-y-1 ps-5">
                {[moduleName, ...cascade].map((name) => (
                  <li key={name}>
                    <code>{name}</code>
                  </li>
                ))}
              </ul>
              {(data?.already_enabled ?? []).length > 0 && (
                <p className="mt-2 text-muted-foreground">
                  {t("catalog.dialog.already_enabled", {
                    modules: (data?.already_enabled ?? []).join(", "),
                  })}
                </p>
              )}
            </div>
          )}
          {applyError instanceof Error && (
            <p role="alert" className="text-sm text-destructive">
              {applyError.message}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => onOpenChange(false)}
              className="min-h-[44px]"
            >
              {t("access.common.cancel")}
            </Button>
            <Button
              type="button"
              disabled={preview.isPending || preview.isError || applying}
              onClick={() => {
                enableMutation.mutate(moduleName, {
                  onSuccess: () => onOpenChange(false),
                });
              }}
              className="min-h-[44px]"
            >
              {applying ? t("catalog.dialog.enabling") : t("catalog.dialog.enable")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    );
  }

  const data = preview.data !== undefined && "to_disable" in preview.data ? preview.data : null;
  const dependents = (data?.to_disable ?? []).filter((name) => name !== moduleName);
  const needsForce = dependents.length > 0;
  const forbidden =
    preview.error instanceof ApiError && preview.error.isForbidden()
      ? t("catalog.dialog.forbidden")
      : null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={t("catalog.dialog.disable_label", { title: moduleTitle })}>
        <DialogHeader>
          <DialogTitle>{t("catalog.dialog.disable_title", { title: moduleTitle })}</DialogTitle>
          <DialogDescription>{t("catalog.dialog.disable_hint")}</DialogDescription>
        </DialogHeader>
        {preview.isPending ? (
          <div
            className="flex flex-col gap-2"
            role="status"
            aria-label={t("catalog.dialog.loading_preview")}
          >
            <Skeleton className="h-5 w-full" />
            <Skeleton className="h-5 w-2/3" />
          </div>
        ) : preview.isError ? (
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
        ) : (
          <div className="text-sm">
            <p className="font-medium">{t("catalog.dialog.will_disable")}</p>
            <ul className="mt-1 list-disc space-y-1 ps-5">
              {[moduleName, ...dependents].map((name) => (
                <li key={name}>
                  <code>{name}</code>
                </li>
              ))}
            </ul>
            {needsForce && (
              <div className="mt-3 flex items-start gap-2 rounded-md border border-border p-3">
                <Checkbox
                  id="module-disable-force"
                  checked={forceAcknowledged}
                  onCheckedChange={(checked) => setForceAcknowledged(checked === true)}
                  aria-describedby="module-disable-force-hint"
                />
                <div>
                  <Label htmlFor="module-disable-force">
                    {t("catalog.dialog.force_label", { count: dependents.length })}
                  </Label>
                  <p id="module-disable-force-hint" className="text-muted-foreground">
                    {t("catalog.dialog.force_hint", {
                      modules: dependents.join(", "),
                      title: moduleTitle,
                    })}
                  </p>
                </div>
              </div>
            )}
          </div>
        )}
        {applyError instanceof Error && (
          <p role="alert" className="text-sm text-destructive">
            {applyError.message}
          </p>
        )}
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            className="min-h-[44px]"
          >
            {t("access.common.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={
              preview.isPending || preview.isError || applying || (needsForce && !forceAcknowledged)
            }
            onClick={() => {
              disableMutation.mutate(
                { name: moduleName, force: needsForce ? true : false },
                { onSuccess: () => onOpenChange(false) },
              );
            }}
            className="min-h-[44px]"
          >
            {applying ? t("catalog.dialog.disabling") : t("catalog.dialog.disable")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
