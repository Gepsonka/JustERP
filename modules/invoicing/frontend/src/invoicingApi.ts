import { callModuleRoute } from "@justerp/engine";

/** A document pointer from a flow-action response (id + naming-series name). */
export interface MadeDocument {
  id: string;
  name: string;
  version: number;
}

/** One source document an invoice can be drafted from. */
export type InvoiceSource = "sales-order" | "delivery-note" | "purchase-order" | "purchase-receipt";

/** The invoice entity each source drafts. */
export const INVOICE_ENTITY: Record<InvoiceSource, string> = {
  "sales-order": "invoicing.SalesInvoice",
  "delivery-note": "invoicing.SalesInvoice",
  "purchase-order": "invoicing.PurchaseInvoice",
  "purchase-receipt": "invoicing.PurchaseInvoice",
};

const SOURCE_PATH: Record<InvoiceSource, string> = {
  "sales-order": "sales-orders",
  "delivery-note": "delivery-notes",
  "purchase-order": "purchase-orders",
  "purchase-receipt": "purchase-receipts",
};

/** One requested source line and the quantity to bill (partial invoices). */
export interface InvoiceLineSelection {
  line: string;
  qty: string;
}

/** Options for a conversion route. */
export interface MakeInvoiceInput {
  posting_date?: string;
  due_date?: string;
  exchange_rate?: string;
  lines?: InvoiceLineSelection[];
}

/** The drafted invoice plus the source document it bills. */
export interface MadeInvoice {
  invoice: MadeDocument;
  source: MadeDocument;
}

/**
 * Draft an invoice for the open quantities of a submitted source
 * document (`POST /api/v1/invoicing/.../make-invoice`). The backend
 * refuses over-billing, a source that is not submitted, and a fully
 * billed source (409); the returned invoice is a draft whose totals the
 * server computed.
 */
export async function makeInvoice(
  source: InvoiceSource,
  sourceId: string,
  input: MakeInvoiceInput,
): Promise<MadeInvoice> {
  return callModuleRoute<MadeInvoice>(
    `/api/v1/invoicing/${SOURCE_PATH[source]}/${encodeURIComponent(sourceId)}/make-invoice`,
    { method: "POST", body: JSON.stringify(input) },
  );
}
