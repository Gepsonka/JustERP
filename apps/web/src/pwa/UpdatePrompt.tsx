import { useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { useSyncExternalStore, type JSX } from "react";
import { applyUpdate, isUpdateReady, postponeUpdate, subscribeToUpdates } from "./appUpdate.js";

/** "New version" notice; reloading is the user's choice, so no input is lost. */
export function UpdatePrompt(): JSX.Element {
  const { t } = useI18n();
  const ready = useSyncExternalStore(subscribeToUpdates, isUpdateReady);
  return (
    // The live region exists before its text, so the notice is announced.
    <div
      role="status"
      className="pointer-events-none fixed inset-x-0 top-[calc(4rem+env(safe-area-inset-top))] z-40 flex justify-center px-4"
    >
      {ready && (
        <div className="pointer-events-auto flex w-full max-w-md flex-col gap-3 rounded-lg border border-border bg-popover p-4 text-popover-foreground shadow-lg">
          <div>
            <p className="text-sm font-semibold">{t("pwa.update.title")}</p>
            <p className="text-sm text-muted-foreground">{t("pwa.update.hint")}</p>
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={postponeUpdate}>
              {t("pwa.update.later")}
            </Button>
            <Button type="button" onClick={applyUpdate}>
              {t("pwa.update.reload")}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
