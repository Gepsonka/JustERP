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
import {
  useClearCustomFieldValues,
  useCustomFields,
  useCustomFieldValues,
} from "../engine/customFields.js";
import { keepMovedFocus } from "../views/keepMovedFocus.js";

/** How long the name must stand still before its values are counted. */
const TYPING_PAUSE_MS = 400;

/** `value` once it has not changed for {@link TYPING_PAUSE_MS}, null until then. */
function useSettled(value: string | null): string | null {
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), TYPING_PAUSE_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return settled === value ? settled : null;
}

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
  /** The name of the new field, or null while it is not a valid one. */
  name: string | null;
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
  name,
  type,
  error,
  onCleared,
}: OldValuesNoticeProps): JSX.Element | null {
  const { t } = useI18n();
  const settled = useSettled(name);
  const fields = useCustomFields(entity).data ?? [];
  const exists = fields.some((field) => field.name === settled);
  const { data } = useCustomFieldValues(entity, exists ? null : settled);
  const clear = useClearCustomFieldValues(entity);
  const [confirming, setConfirming] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const stalled = useStalled(data?.clearing === true ? data.records : null);
  if (settled === null || exists || data === undefined || data.records === 0) {
    if (error === undefined) return null;
    return (
      <p role="alert" className="text-sm text-destructive">
        {error}
      </p>
    );
  }

  const count = data.records;
  const values = { name: settled, count };
  if (data.clearing && !stalled) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("custom.old_values.clearing", values)}
      </p>
    );
  }
  let message: string;
  if (data.clearing) message = t("custom.old_values.stalled", values);
  else if (data.deleted_type === null) message = t("custom.old_values.unknown", values);
  else if (data.deleted_type === type) message = t("custom.old_values.back", values);
  else message = t("custom.old_values.blocked", { ...values, type: data.deleted_type });

  return (
    <div className="grid justify-items-start gap-2 rounded-md border border-border p-3">
      <p
        role={error === undefined ? "status" : "alert"}
        className={error === undefined ? "text-sm" : "text-sm text-destructive"}
      >
        {message}
      </p>
      {!data.clearing && type === "select" && data.deleted_type === type && (
        <p className="text-sm">{t("custom.old_values.options")}</p>
      )}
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
              {t("custom.old_values.confirm_text", values)}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("access.common.cancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() =>
                clear.mutate({ name: settled, records: count }, { onSuccess: onCleared })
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
