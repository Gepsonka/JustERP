import { useI18n, type RecordActionSlotProps, useMayCreate } from "@justerp/engine";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
} from "@justerp/ui";
import { Receipt, ReceiptText } from "lucide-react";
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { INVOICE_ENTITY, makeInvoice, type InvoiceSource } from "./invoicingApi.js";

interface SourceConfig {
  source: InvoiceSource;
  titleKey: string;
  descriptionKey: string;
  actionKey: string;
  icon: typeof Receipt;
}

const SALES: SourceConfig = {
  source: "sales-order",
  titleKey: "invoicing.sales.dialog_title",
  descriptionKey: "invoicing.sales.dialog_description",
  actionKey: "invoicing.sales.create_action",
  icon: ReceiptText,
};

const DELIVERY: SourceConfig = {
  ...SALES,
  source: "delivery-note",
  titleKey: "invoicing.sales.delivery_dialog_title",
  descriptionKey: "invoicing.sales.delivery_dialog_description",
};

const PURCHASE: SourceConfig = {
  source: "purchase-order",
  titleKey: "invoicing.purchase.dialog_title",
  descriptionKey: "invoicing.purchase.dialog_description",
  actionKey: "invoicing.purchase.create_action",
  icon: Receipt,
};

const RECEIPT: SourceConfig = {
  ...PURCHASE,
  source: "purchase-receipt",
  titleKey: "invoicing.purchase.receipt_dialog_title",
  descriptionKey: "invoicing.purchase.receipt_dialog_description",
};

/** The button config for an open document, or `null` for other entities. */
function configFor(entity: string | undefined): SourceConfig | null {
  switch (entity) {
    case "sales.SalesOrder":
      return SALES;
    case "sales.DeliveryNote":
      return DELIVERY;
    case "purchasing.PurchaseOrder":
      return PURCHASE;
    case "purchasing.PurchaseReceipt":
      return RECEIPT;
    default:
      return null;
  }
}

/** Local calendar date (UTC would prefill yesterday/tomorrow near midnight). */
function today(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/**
 * "Create Invoice" button for the submitted order/delivery/receipt forms
 * (issue #60). Registered on the four source entities' record-action
 * slots, so the Sales and Purchasing modules host it without knowing
 * this module. It opens a dialog for the invoice date, due date and an
 * optional exchange-rate override and bills every open quantity (the
 * backend computes the remainder, so a re-run after a partial invoice
 * stays correct; partial invoices can name explicit lines through the
 * API). Renders nothing for other entities, unsaved documents,
 * unsubmitted or cancelled sources, or callers without the source write
 * grant.
 */
export function MakeInvoiceButton(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const config = configFor(props.entity);
  const offered =
    config !== null &&
    typeof props.documentId === "string" &&
    props.canWrite !== false &&
    props.docstatus === 1;
  const mayCreate = useMayCreate(offered ? INVOICE_ENTITY[config.source] : null);
  if (config === null || typeof props.documentId !== "string" || !mayCreate) return null;
  const Icon = config.icon;
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Icon className="size-4" aria-hidden="true" />
        {t(config.actionKey)}
      </Button>
      {open && (
        <InvoiceDialog
          config={config}
          sourceId={props.documentId}
          reload={props.reload}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function InvoiceDialog({
  config,
  sourceId,
  reload,
  onClose,
}: {
  config: SourceConfig;
  sourceId: string;
  reload?: () => void;
  onClose: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [postingDate, setPostingDate] = useState(today());
  const [dueDate, setDueDate] = useState("");
  const [exchangeRate, setExchangeRate] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onCreate(): Promise<void> {
    if (postingDate === "") {
      setError(t("invoicing.dialog.no_posting_date"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await makeInvoice(config.source, sourceId, {
        posting_date: postingDate,
        ...(dueDate === "" ? {} : { due_date: dueDate }),
        ...(exchangeRate === "" ? {} : { exchange_rate: exchangeRate }),
      });
      reload?.();
      onClose();
      void navigate(`/app/${INVOICE_ENTITY[config.source]}/${created.invoice.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("invoicing.dialog.create_failed"));
    } finally {
      setBusy(false);
    }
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
          <DialogTitle>{t(config.titleKey)}</DialogTitle>
          <DialogDescription>{t(config.descriptionKey)}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="invoicing-posting-date">{t("invoicing.dialog.posting_date")}</Label>
            <Input
              id="invoicing-posting-date"
              type="date"
              required
              disabled={busy}
              value={postingDate}
              onChange={(event) => setPostingDate(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="invoicing-due-date">{t("invoicing.dialog.due_date")}</Label>
            <Input
              id="invoicing-due-date"
              type="date"
              disabled={busy}
              value={dueDate}
              onChange={(event) => setDueDate(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="invoicing-exchange-rate">{t("invoicing.dialog.exchange_rate")}</Label>
            <Input
              id="invoicing-exchange-rate"
              inputMode="decimal"
              disabled={busy}
              value={exchangeRate}
              onChange={(event) => setExchangeRate(event.target.value)}
            />
            <p className="text-sm text-muted-foreground">
              {t("invoicing.dialog.exchange_rate_hint")}
            </p>
          </div>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
            {t("invoicing.dialog.cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={() => void onCreate()}>
            {t("invoicing.dialog.create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
