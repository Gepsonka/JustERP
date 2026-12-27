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

/** What a draft invoice still lacks: catalog keys and what their texts name. */
export interface DraftHints {
  hints: { code: string; params: Record<string, string> }[];
}

export async function fetchDraftHints(invoiceId: string): Promise<DraftHints> {
  return callModuleRoute<DraftHints>(
    `/api/v1/invoicing/sales-invoices/${encodeURIComponent(invoiceId)}/hints`,
  );
}

/** Address fields that a customer record fills in on a sales invoice. */
export const ADDRESS_FIELDS = [
  "party_address_line1",
  "party_address_line2",
  "party_postal_code",
  "party_city",
  "party_address_country",
] as const;

/** What choosing a customer record fills in, by field of the invoice. */
export type BillingDetails = Record<
  "customer" | "tax_number" | (typeof ADDRESS_FIELDS)[number],
  string | null
>;

export async function fetchBillingDetails(customerId: string): Promise<BillingDetails> {
  return callModuleRoute<BillingDetails>(
    `/api/v1/invoicing/customers/${encodeURIComponent(customerId)}/billing-details`,
  );
}

const CUSTOMER_PATH = "/api/v1/resource/crm.Customer";

export interface CustomerHit {
  id: string;
  label: string;
  name: string;
}

/** Customers for the picker, as far as the caller may read them. */
export async function searchCustomers(query: string, signal: AbortSignal): Promise<CustomerHit[]> {
  const params = new URLSearchParams({ q: query, limit: "20" });
  const found = await callModuleRoute<{ items: Partial<Record<string, string | null>>[] }>(
    `${CUSTOMER_PATH}/search?${params.toString()}`,
    { signal },
  );
  return found.items.map((item) => ({
    id: item.id ?? "",
    label: item.customer_name ?? "",
    name: item.name ?? "",
  }));
}
