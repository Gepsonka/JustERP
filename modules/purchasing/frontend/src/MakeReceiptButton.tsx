import { recordDocLines, useI18n, type RecordActionSlotProps } from "@justerp/engine";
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
import { ClipboardCheck } from "lucide-react";
import { useEffect, useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { listWarehouses, makeReceipt, type WarehouseOption } from "./purchasingApi.js";

interface LineSelection {
  lineId: string;
  item: string;
  orderQty: string;
  included: boolean;
  qty: string;
}

function stringField(row: Record<string, unknown>, field: string): string {
  const value = row[field];
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  return typeof value === "string" ? value : String(value ?? "");
}

/**
 * Editable rows from the order's `lines` child table. Every line starts
 * included at its full order quantity — the open quantities
 * preselected — and the server enforces the remainder, so a re-run
 * after a partial receipt surfaces what is still open as an error
 * instead of over-receiving.
 */
function selectionsFromDoc(doc: unknown): LineSelection[] {
  return recordDocLines(doc, "lines")
    .filter((row) => typeof row.id === "string" && row.id.length > 0)
    .map((row) => {
      const qty = stringField(row, "qty");
      return {
        lineId: row.id as string,
        item: stringField(row, "item"),
        orderQty: qty,
        included: true,
        qty,
      };
    });
}

/** The states of an order without its approval; the server decides. */
const NOT_APPROVED = new Set(["", "Draft", "Pending Approval", "Rejected"]);

/**
 * "Create Receipt" button for the `purchasing.PurchaseOrder.form.actions`
 * slot (issue #273). Opens a dialog over the approved order: a target
 * warehouse (required — orders carry none) and, for partial receipts,
 * a per-line picker with quantities. The default receives every open
 * quantity (the API computes the remainder); the picker sends explicit
 * lines instead. After creation the form refreshes and the new draft
 * receipt opens. Renders nothing for other entities, unsaved documents,
 * unapproved orders, or callers without the write grant.
 */
export function MakeReceiptButton(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);

  const entity = props.entity;
  const documentId = props.documentId;
  if (entity !== "purchasing.PurchaseOrder" || typeof documentId !== "string") return null;
  if (props.canWrite === false || props.docstatus !== 1) return null;
  // A company may add stages after the approval, so any other state counts.
  if (NOT_APPROVED.has(props.workflowState ?? "")) return null;

  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <ClipboardCheck className="size-4" aria-hidden="true" />
        {t("purchasing.receipt.create_action")}
      </Button>
      {open && (
        <ReceiptDialog
          orderId={documentId}
          doc={props.doc}
          reload={props.reload}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function ReceiptDialog({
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
      setError(t("purchasing.receipt.no_warehouse"));
      return;
    }
    const wanted = partial ? lines.filter((line) => line.included) : [];
    if (partial && wanted.length === 0) {
      setError(t("purchasing.receipt.no_lines"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await makeReceipt(orderId, {
        warehouse,
        ...(partial
          ? {
              lines: wanted.map((line) => ({
                purchase_order_line: line.lineId,
                qty: line.qty === "" ? line.orderQty : line.qty,
              })),
            }
          : {}),
      });
      reload?.();
      onClose();
      void navigate(`/app/purchasing.PurchaseReceipt/${created.receipt.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("purchasing.receipt.create_failed"));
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
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("purchasing.receipt.dialog_title")}</DialogTitle>
          <DialogDescription>{t("purchasing.receipt.dialog_description")}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="purchasing-receipt-warehouse">
              {t("purchasing.receipt.warehouse")}
            </Label>
            <select
              id="purchasing-receipt-warehouse"
              className="rounded-md border border-input bg-background px-3 py-2 text-sm"
              value={warehouse}
              disabled={warehouses === null || busy}
              onChange={(event) => setWarehouse(event.target.value)}
            >
              <option value="">
                {warehouses === null ? "…" : t("purchasing.receipt.warehouse")}
              </option>
              {(warehouses ?? []).map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
            {warehouses !== null && warehouses.length === 0 && (
              <p role="alert" className="text-sm text-destructive">
                {t("purchasing.receipt.load_failed")}
              </p>
            )}
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium">{t("purchasing.receipt.lines")}</legend>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="purchasing-receipt-mode"
                checked={!partial}
                onChange={() => setPartial(false)}
              />
              {t("purchasing.receipt.mode_all")}
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="purchasing-receipt-mode"
                checked={partial}
                onChange={() => setPartial(true)}
              />
              {t("purchasing.receipt.mode_partial")}
            </label>
          </fieldset>
          {partial && (
            <ul className="flex flex-col gap-2">
              {lines.map((line, index) => (
                <li key={line.lineId} className="flex items-center gap-2">
                  <Checkbox
                    id={`purchasing-receipt-line-${line.lineId}`}
                    checked={line.included}
                    disabled={busy}
                    onCheckedChange={(checked) => setLineIncluded(line.lineId, checked === true)}
                    aria-label={`${t("purchasing.receipt.include")} ${index + 1}`}
                  />
                  <span className="min-w-0 flex-1 truncate text-sm" title={line.item}>
                    {line.item}
                  </span>
                  <Label htmlFor={`purchasing-receipt-qty-${line.lineId}`} className="sr-only">
                    {`${t("purchasing.receipt.quantity")} ${index + 1}`}
                  </Label>
                  <Input
                    id={`purchasing-receipt-qty-${line.lineId}`}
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
            {t("purchasing.receipt.cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={() => void onCreate()}>
            {t("purchasing.receipt.create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
