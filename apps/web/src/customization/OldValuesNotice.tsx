import { useI18n } from "@justerp/engine";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  Button,
} from "@justerp/ui";
import { useEffect, useRef, useState, type JSX } from "react";
import { useClearCustomFieldValues } from "../engine/customFields.js";
import { keepMovedFocus } from "../views/keepMovedFocus.js";
import { comeBack, type OldValues } from "./useOldValues.js";

/** How long a clearing may stand still: a record in use is tried again after 30 seconds. */
const STALLED_MS = 90_000;

/** Whether `left`, the records a clearing still has to do, has not changed for a while. */
function useStalled(left: number | null): boolean {
  const [stalled, setStalled] = useState<number | null>(null);
  useEffect(() => {
    if (left === null) return undefined;
    const timer = setTimeout(() => setStalled(left), STALLED_MS);
    return () => clearTimeout(timer);
  }, [left]);
  return left !== null && stalled === left;
}

export interface OldValuesNoticeProps {
  entity: string;
  /** A field of rows: what still holds a value are rows, not records. */
  ofRows?: boolean;
  /** What the new field finds in the records, if anything. */
  old: OldValues | null;
  /** The type of the new field. */
  type: string;
  /** Why the server refused the type. The notice says it with the current number. */
  error?: string | undefined;
  onCleared: () => void;
}

/**
 * Tells what a new custom field finds in the records. The values of a
 * deactivated field of the same name come back if the type is the same; with
 * another type they are in the way until the user clears them here. A clearing
 * that stands still can be started again.
 */
export function OldValuesNotice({
  entity,
  ofRows = false,
  old,
  type,
  error,
  onCleared,
}: OldValuesNoticeProps): JSX.Element | null {
  const { t } = useI18n();
  const clear = useClearCustomFieldValues(entity);
  const [confirming, setConfirming] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const stalled = useStalled(old?.clearing === true ? old.records : null);
  if (old === null) {
    if (error === undefined) return null;
    return (
      <p role="alert" className="text-sm text-destructive">
        {error}
      </p>
    );
  }

  const counted = (key: string): string => (ofRows ? `${key}_rows` : key);
  const count = old.records;
  const values = { name: old.name, count };
  const back = comeBack(old, type);
  if (old.clearing && !stalled) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t(counted("custom.old_values.clearing"), values)}
      </p>
    );
  }
  let message: string;
  if (old.clearing) message = t(counted("custom.old_values.stalled"), values);
  else if (old.deleted_type === null) message = t(counted("custom.old_values.unknown"), values);
  else if (back) message = t(counted("custom.old_values.back"), values);
  else message = t(counted("custom.old_values.blocked"), { ...values, type: old.deleted_type });

  return (
    <div className="grid justify-items-start gap-2 rounded-md border border-border p-3">
      <p
        role={error === undefined ? "status" : "alert"}
        className={error === undefined ? "text-sm" : "text-sm text-destructive"}
      >
        {message}
      </p>
      {back && type === "select" && (
        <p className="text-sm">{t(counted("custom.old_values.options"))}</p>
      )}
      {back && old.personal_data && <p className="text-sm">{t("custom.old_values.personal")}</p>}
      <Button
        ref={opener}
        type="button"
        variant="outline"
        size="sm"
        disabled={clear.isPending}
        onClick={() => setConfirming(true)}
      >
        {t("custom.old_values.clear")}
      </Button>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent
          onCloseAutoFocus={(event) => {
            // The dialog has no trigger to give the focus back to.
            if (!keepMovedFocus(event) && opener.current?.isConnected) {
              event.preventDefault();
              opener.current.focus();
            }
          }}
        >
          <AlertDialogHeader>
            <AlertDialogTitle>{t("custom.old_values.confirm_title", values)}</AlertDialogTitle>
            <AlertDialogDescription>
              {t(counted("custom.old_values.confirm_text"), values)}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("access.common.cancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() =>
                clear.mutate({ name: old.name, records: count }, { onSuccess: onCleared })
              }
            >
              {t("custom.old_values.clear")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
