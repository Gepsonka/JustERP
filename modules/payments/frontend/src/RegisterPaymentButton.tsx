import { recordDocField, useI18n, type RecordActionSlotProps, useMayCreate } from "@justerp/engine";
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
  LinkWidget,
  PendingLinksScope,
  useAfterLinks,
  type LinkOption,
} from "@justerp/ui";
import { HandCoins } from "lucide-react";
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import {
  loadAccountLabel,
  registerPayment,
  searchAccounts,
  type RegisterPaymentInput,
} from "./paymentsApi.js";

/** Invoice entities that can record a payment. */
const INVOICE_ENTITIES = new Set(["invoicing.SalesInvoice", "invoicing.PurchaseInvoice"]);

/** Local calendar date (UTC would prefill yesterday/tomorrow near midnight). */
function today(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

function parseAmount(value: string | null): number {
  if (value === null || value.trim() === "") return 0;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * "Register payment" button for the submitted sales/purchase invoice
 * forms (issue #61). Registered on the invoice record-action slots, so
 * the invoicing module hosts it without knowing this module. It opens a
 * dialog for the amount (defaulting to the outstanding balance), posting
 * date, payment account and reference, then creates and submits the
 * payment and opens it. Any amount above the outstanding balance becomes
 * an advance. Renders nothing for other entities, unsaved, cancelled or
 * fully paid invoices, or callers without the invoice write grant.
 */
export function RegisterPaymentButton(props: RecordActionSlotProps): JSX.Element | null {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const entity = props.entity;
  const documentId = props.documentId;
  const offered =
    entity !== undefined &&
    INVOICE_ENTITIES.has(entity) &&
    typeof documentId === "string" &&
    props.canWrite !== false &&
    props.docstatus === 1 &&
    parseAmount(recordDocField(props.doc, "outstanding_amount")) > 0;
  const mayCreate = useMayCreate(offered ? "payments.PaymentEntry" : null);
  if (entity === undefined || typeof documentId !== "string" || !mayCreate) return null;
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <HandCoins className="size-4" aria-hidden="true" />
        {t("payments.invoice.register_action")}
      </Button>
      {open && (
        <PaymentDialog
          entity={entity}
          documentId={documentId}
          doc={props.doc}
          reload={props.reload}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function PaymentDialog({
  entity,
  documentId,
  doc,
  reload,
  onClose,
}: {
  entity: string;
  documentId: string;
  doc: unknown;
  reload?: () => void;
  onClose: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const outstanding = recordDocField(doc, "outstanding_amount") ?? "";
  const currency = recordDocField(doc, "currency_code") ?? "USD";
  const [amount, setAmount] = useState(outstanding);
  const [postingDate, setPostingDate] = useState(today());
  const [paymentAccount, setPaymentAccount] = useState<string | null>(null);
  const [reference, setReference] = useState("");
  const [exchangeRate, setExchangeRate] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onCreate(): Promise<void> {
    if (parseAmount(amount) <= 0) {
      setError(t("payments.invoice.no_amount"));
      return;
    }
    if (paymentAccount === null) {
      setError(t("payments.invoice.payment_account"));
      return;
    }
    setSending(true);
    setError(null);
    try {
      const input: RegisterPaymentInput = {
        amount,
        posting_date: postingDate,
        payment_account: paymentAccount,
      };
      if (reference.trim() !== "") input.reference = reference.trim();
      if (exchangeRate.trim() !== "") input.exchange_rate = exchangeRate.trim();
      const result = await registerPayment(entity, documentId, input);
      reload?.();
      onClose();
      void navigate(`/app/payments.PaymentEntry/${result.payment.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("payments.invoice.failed"));
    } finally {
      setSending(false);
    }
  }

  const { links, run, waiting } = useAfterLinks(() => void onCreate());
  const busy = sending || waiting;

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("payments.invoice.dialog_title")}</DialogTitle>
          <DialogDescription>{t("payments.invoice.dialog_description")}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <p className="text-sm text-muted-foreground">
            {t("payments.invoice.outstanding")}: {outstanding} {currency}
          </p>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-amount">{t("payments.invoice.amount")}</Label>
            <Input
              id="payments-amount"
              inputMode="decimal"
              required
              disabled={busy}
              value={amount}
              onChange={(event) => setAmount(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-posting-date">{t("payments.invoice.posting_date")}</Label>
            <Input
              id="payments-posting-date"
              type="date"
              required
              disabled={busy}
              value={postingDate}
              onChange={(event) => setPostingDate(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <PendingLinksScope links={links}>
              <LinkWidget
                def={{
                  name: "payment_account",
                  type: "link",
                  label: t("payments.invoice.payment_account"),
                  target: "accounting.Account",
                  options: { placeholder: t("payments.invoice.payment_account") },
                }}
                value={paymentAccount}
                onChange={(value: unknown) =>
                  setPaymentAccount(typeof value === "string" && value !== "" ? value : null)
                }
                disabled={busy}
                onSearch={(query: string, signal: AbortSignal): Promise<LinkOption[]> =>
                  searchAccounts(query, signal)
                }
                loadLabel={(id: string): Promise<string | null> => loadAccountLabel(id)}
              />
            </PendingLinksScope>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-reference">{t("payments.invoice.reference")}</Label>
            <Input
              id="payments-reference"
              disabled={busy}
              value={reference}
              onChange={(event) => setReference(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-exchange-rate">{t("payments.invoice.exchange_rate")}</Label>
            <Input
              id="payments-exchange-rate"
              inputMode="decimal"
              disabled={busy}
              value={exchangeRate}
              onChange={(event) => setExchangeRate(event.target.value)}
            />
          </div>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="ghost" disabled={sending} onClick={onClose}>
            {t("payments.invoice.cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={run}>
            {t("payments.invoice.create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
