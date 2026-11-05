import { useEffect, useState } from "react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { Truck } from "lucide-react";
import {
  recordDocField,
  recordDocLines,
  useI18n,
  type RecordActionSlotProps,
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
  Input,
  Label,
} from "@justerp/ui";
import { listWarehouses, makeDelivery, type WarehouseOption } from "./salesApi.js";

interface LineSelection {
  lineId: string;
  item: string;
  orderQty: string;
  included: boolean;
  qty: string;
}

function stringField(row: Record<string, unknown>, field: string): string {
  const value = row[field];
  return typeof value === "string" ? value : String(value ?? "");
}

/** Editable rows from the order's `lines` child table (all included at full quantity). */
function selectionsFromDoc(doc: unknown): LineSelection[] {
  return recordDocLines(doc, "lines")
    .filter((row) => typeof row["id"] === "string" && (row["id"] as string).length > 0)
    .map((row) => {
      const qty = stringField(row, "qty");
      return {
        lineId: row["id"] as string,
        item: stringField(row, "item"),
        orderQty: qty,
        included: true,
        qty,
      };
    });
}

const TERMINAL_ORDER_STATUSES = new Set(["Completed", "Cancelled"]);

/**
 * "Create Delivery Note" button for the `sales.SalesOrder.form.actions`
 * slot (issue #273). Opens a dialog over the submitted order: a
 * warehouse (required — the shipment's source) and, for partial
 * deliveries, a per-line picker with quantities. The default ships
 * every undelivered quantity (the API computes the remainder, so a
 * re-run after a partial delivery stays correct); the picker sends
 * explicit lines instead. After creation the form refreshes and the
 * new draft note opens. Renders nothing for other entities, unsaved
 * documents, unsubmitted or terminal orders, or callers without the
 * write grant.
 */
export function MakeDeliveryButton(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);

  const entity = props.entity;
  const documentId = props.documentId;
  const status = recordDocField(props.doc, "status");
  if (entity !== "sales.SalesOrder" || typeof documentId !== "string") return null;
  if (props.canWrite === false || props.docstatus !== 1) return null;
  if (status !== null && TERMINAL_ORDER_STATUSES.has(status)) return null;

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
      >
        <Truck className="size-4" aria-hidden="true" />
        {t("sales.delivery.create_action")}
      </Button>
      {open && (
        <DeliveryDialog
          orderId={documentId}
          doc={props.doc}
          reload={props.reload}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function DeliveryDialog({
  orderId,
  doc,
  reload,
  onClose,
}: {
  orderId: string;
  doc: unknown;
  reload?: () => void;
  onClose: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [warehouses, setWarehouses] = useState<WarehouseOption[] | null>(null);
  const [warehouse, setWarehouse] = useState("");
  const [partial, setPartial] = useState(false);
  const [lines, setLines] = useState<LineSelection[]>(() => selectionsFromDoc(doc));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void listWarehouses()
      .then((options) => {
        if (!cancelled) setWarehouses(options);
      })
      .catch(() => {
        if (!cancelled) setWarehouses([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function onCreate(): Promise<void> {
    if (warehouse === "") {
      setError(t("sales.delivery.no_warehouse"));
      return;
    }
    const wanted = partial ? lines.filter((line) => line.included) : [];
    if (partial && wanted.length === 0) {
      setError(t("sales.delivery.no_lines"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await makeDelivery(orderId, {
        warehouse,
        ...(partial
          ? {
              lines: wanted.map((line) => ({
                sales_order_line: line.lineId,
                qty: line.qty === "" ? line.orderQty : line.qty,
              })),
            }
          : {}),
      });
      reload?.();
      onClose();
      navigate(`/app/sales.DeliveryNote/${created.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("sales.delivery.create_failed"));
    } finally {
      setBusy(false);
    }
  }

  function setLineQty(lineId: string, qty: string): void {
    setLines((current) =>
      current.map((line) => (line.lineId === lineId ? { ...line, qty } : line)),
    );
  }

  function setLineIncluded(lineId: string, included: boolean): void {
    setLines((current) =>
      current.map((line) => (line.lineId === lineId ? { ...line, included } : line)),
    );
  }

  return (
    <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("sales.delivery.dialog_title")}</DialogTitle>
          <DialogDescription>{t("sales.delivery.dialog_description")}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="sales-delivery-warehouse">{t("sales.delivery.warehouse")}</Label>
            <select
              id="sales-delivery-warehouse"
              className="rounded-md border border-input bg-background px-3 py-2 text-sm"
              value={warehouse}
              disabled={warehouses === null || busy}
              onChange={(event) => setWarehouse(event.target.value)}
            >
              <option value="">
                {warehouses === null ? "…" : t("sales.delivery.warehouse")}
              </option>
              {(warehouses ?? []).map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
            {warehouses !== null && warehouses.length === 0 && (
              <p role="alert" className="text-sm text-destructive">
                {t("sales.delivery.load_failed")}
              </p>
            )}
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium">{t("sales.delivery.lines")}</legend>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="sales-delivery-mode"
                checked={!partial}
                onChange={() => setPartial(false)}
              />
              {t("sales.delivery.mode_all")}
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="sales-delivery-mode"
                checked={partial}
                onChange={() => setPartial(true)}
              />
              {t("sales.delivery.mode_partial")}
            </label>
          </fieldset>
          {partial && (
            <ul className="flex flex-col gap-2">
              {lines.map((line, index) => (
                <li key={line.lineId} className="flex items-center gap-2">
                  <Checkbox
                    id={`sales-delivery-line-${line.lineId}`}
                    checked={line.included}
                    disabled={busy}
                    onCheckedChange={(checked) =>
                      setLineIncluded(line.lineId, checked === true)
                    }
                    aria-label={`${t("sales.delivery.include")} ${index + 1}`}
                  />
                  <span className="min-w-0 flex-1 truncate text-sm" title={line.item}>
                    {line.item}
                  </span>
                  <Label
                    htmlFor={`sales-delivery-qty-${line.lineId}`}
                    className="sr-only"
                  >
                    {`${t("sales.delivery.quantity")} ${index + 1}`}
                  </Label>
                  <Input
                    id={`sales-delivery-qty-${line.lineId}`}
                    className="w-24"
                    inputMode="decimal"
                    disabled={busy || !line.included}
                    value={line.qty}
                    placeholder={line.orderQty}
                    onChange={(event) => setLineQty(line.lineId, event.target.value)}
                  />
                </li>
              ))}
            </ul>
          )}
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
            {t("sales.delivery.cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={() => void onCreate()}>
            {t("sales.delivery.create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
