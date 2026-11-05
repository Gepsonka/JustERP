import { useState } from "react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { ShoppingCart } from "lucide-react";
import {
  recordDocField,
  useI18n,
  type RecordActionSlotProps,
} from "@justerp/engine";
import { Button } from "@justerp/ui";
import { makeOrder } from "./salesApi.js";

/**
 * "Create Sales Order" button for the `sales.Quotation.form.actions`
 * slot (issue #273). Converts the open Accepted quotation through
 * `POST /api/v1/sales/quotations/{id}/make-order`, refreshes the
 * quotation form and navigates to the new draft order. Renders nothing
 * for other entities, unsaved documents, non-accepted quotations, or
 * callers without the write grant — the server still enforces the
 * state and permission gates, so a stale form surfaces the 409/403 as
 * an error instead of navigating.
 */
export function MakeOrderButton(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const entity = props.entity;
  const documentId = props.documentId;
  const status = recordDocField(props.doc, "status");
  if (entity !== "sales.Quotation" || typeof documentId !== "string") return null;
  if (props.canWrite === false || status !== "Accepted") return null;

  async function onCreate(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const created = await makeOrder(documentId as string);
      props.reload?.();
      navigate(`/app/sales.SalesOrder/${created.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("sales.order.create_failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy}
        onClick={() => void onCreate()}
      >
        <ShoppingCart className="size-4" aria-hidden="true" />
        {t("sales.order.create_action")}
      </Button>
      {error !== null && (
        <span role="alert" className="text-sm text-destructive">
          {error}
        </span>
      )}
    </>
  );
}
