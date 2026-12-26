import { useI18n, type RecordActionSlotProps } from "@justerp/engine";
import type { JSX } from "react";

/**
 * An order from before the approval limit existed fits neither approver's
 * condition, so the form offers no Approve button (issue #426). This says why,
 * and what to do.
 */
export function MissingLimitNote(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const { doc } = props;
  if (props.workflowState !== "Pending Approval") return null;
  if (typeof doc !== "object" || doc === null || !("approval_limit_cents" in doc)) return null;
  if (doc.approval_limit_cents !== null) return null;
  return (
    <p role="alert" className="basis-full text-sm text-destructive">
      {t("purchasing.error.approval_limit_missing")}
    </p>
  );
}
