/**
 * Typed client for the payments module (issue #61).
 *
 * Mutations go through the stable `api_prefix` (`/api/v1/payments/...`)
 * via `callModuleRoute`, which carries the session token and turns a
 * problem response into an Error with the server's message. Generic
 * reads (bank accounts, chart accounts) use the resource API so grants
 * and field permissions apply exactly like every other screen.
 */
import { callModuleRoute, postOnce } from "@justerp/engine";
import type { LinkOption } from "@justerp/ui";

/** Stable module mount (manifest `api_prefix`). */
const BASE = "/api/v1/payments";

/** One bank account row from the generic resource API. */
export interface BankAccountDocument {
  id: string;
  name: string;
  bank_name: string;
  account_number: string | null;
  iban: string | null;
  account: string;
  currency_code: string;
  active: boolean;
}

/** One statement line returned by the reconciliation endpoint. */
export interface StatementLine {
  id: string;
  name: string;
  statement: string;
  bank_account: string;
  line_date: string;
  description: string;
  amount: string;
  currency_code: string;
  reference: string | null;
  status: "Unmatched" | "Matched";
  payment_entry: string | null;
  payment_name?: string | null;
  matched_amount: string;
  suggestions: MatchSuggestion[];
}

/** A scored candidate payment for one statement line. */
export interface MatchSuggestion {
  payment_entry: CandidatePayment;
  score: number;
  remaining_amount: string;
}

/** A submitted payment the matching pane may use. */
export interface CandidatePayment {
  id: string;
  name: string;
  payment_type: "Receive" | "Pay";
  party: string;
  posting_date: string;
  amount: string;
  currency_code: string;
  reference: string | null;
  bank_account: string | null;
  payment_account: string;
}

/** Which statement, and in which version it was seen. */
export interface StatementRef {
  id: string;
  name: string;
  version: number;
}

/** Statement header returned with the reconciliation data. */
export interface StatementDocument extends StatementRef {
  bank_account: string;
  statement_date: string;
  opening_balance?: string;
  closing_balance: string;
  currency_code: string;
  source_file_name: string | null;
}

/** Everything the two-pane reconciliation page needs. */
export interface ReconciliationResponse {
  bank_account: BankAccountDocument;
  statement: StatementDocument | null;
  lines: StatementLine[];
  payments: CandidatePayment[];
  matched_totals: Record<string, string>;
  unmatched_amount: string;
  summary: {
    gl_balance: string | null;
    statement_closing_balance: string;
    difference: string | null;
    unmatched_amount: string;
    currency_code: string;
    places: number;
    as_of: string | null;
    gl_available: boolean;
    unavailable_reason: string | null;
  };
}

/** A value of the file that would be another one if the file were written differently. */
export interface ReadValue {
  field: "date" | "amount";
  /** The headings are row 1. */
  row: number;
  written: string;
  /** What it was read as: an ISO date or a plain number. */
  value: string;
}

/** Result of a CSV statement import. */
export interface StatementImportResult {
  statement: StatementDocument;
  /** False when the same file was imported before: then nothing changed. */
  created: boolean;
  line_count: number;
  /** Without `created`: how many lines keep the statement from being replaced. */
  lines_with_payment: number;
  /** With `created`: the first date and the first amount that could be read differently. */
  read_as: ReadValue[];
}

/** What stands before the decimals. */
export type DecimalSign = "," | ".";
/** Which part of a date comes first, second and third. */
export type DateOrder = "ymd" | "dmy" | "mdy";

/** Input for one CSV statement import. */
export interface StatementImportInput {
  bank_account: string;
  statement_date: string;
  opening_balance?: string;
  closing_balance: string;
  currency_code?: string;
  csv_text: string;
  mapping: Record<string, string>;
  delimiter?: string;
  /** How the file writes dates; left out, the file must show it. */
  date_order?: DateOrder;
  /** What the file has before the decimals; left out, the file must show it. */
  decimal_sign?: DecimalSign;
  source_file_name?: string;
  /** The id of the statement that is deleted with its lines, for this file to take its place. */
  replaces?: string;
}

/** Record and submit a payment against a submitted invoice. */
export interface RegisterPaymentInput {
  amount: string;
  posting_date: string;
  payment_account: string;
  bank_account?: string;
  reference?: string;
  exchange_rate?: string;
}

/** A created payment: `docstatus` 0 while it waits for its approval workflow. */
export interface PaymentRef {
  id: string;
  name: string;
  version: number;
  docstatus: 0 | 1 | 2;
}

/** One payment returned by the register action. */
export interface RegisterPaymentResult {
  payment: PaymentRef;
  invoice: Record<string, unknown>;
}

/** The payment created from a statement line and its matched line. */
export interface CreatedPayment {
  payment: PaymentRef;
  line: StatementLine;
}

function resourcePath(entity: string, query = ""): string {
  return `/api/v1/resource/${entity}${query}`;
}

/** Bank accounts the caller may read (generic list, one page). */
export async function listBankAccounts(): Promise<BankAccountDocument[]> {
  const result = await callModuleRoute<{ items: BankAccountDocument[] }>(
    resourcePath("payments.BankAccount", "?limit=100&order_by=bank_name"),
    { method: "GET" },
  );
  return result.items;
}

/** Chart account search for the LinkWidget. */
export async function searchAccounts(query: string, signal: AbortSignal): Promise<LinkOption[]> {
  const params = new URLSearchParams({ q: query, limit: "20" });
  const result = await callModuleRoute<{ items: Record<string, unknown>[] }>(
    resourcePath("accounting.Account/search", `?${params.toString()}`),
    { method: "GET", signal },
  );
  return result.items.map((item) => ({
    id: String(item.id),
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    label: String(item.account_name ?? ""),
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    name: String(item.account_code ?? ""),
  }));
}

/** Display title of one chart account id. */
export async function loadAccountLabel(id: string): Promise<string | null> {
  try {
    const doc = await callModuleRoute<Record<string, unknown>>(
      resourcePath(`accounting.Account/${encodeURIComponent(id)}`),
      { method: "GET" },
    );
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    return `${String(doc.account_code ?? "")} ${String(doc.account_name ?? "")}`.trim();
  } catch {
    return null;
  }
}

/** Reconciliation data for a bank account (latest statement by default). */
export async function fetchReconciliation(
  bankAccount: string,
  statement?: string,
): Promise<ReconciliationResponse> {
  const params = new URLSearchParams({ bank_account: bankAccount });
  if (statement !== undefined && statement !== "") params.set("statement", statement);
  return callModuleRoute<ReconciliationResponse>(`${BASE}/reconciliation?${params.toString()}`, {
    method: "GET",
  });
}

/** Match one statement line to a submitted payment. */
export async function matchLine(
  lineId: string,
  paymentEntry: string,
): Promise<{ line: StatementLine }> {
  return callModuleRoute<{ line: StatementLine }>(
    `${BASE}/statement-lines/${encodeURIComponent(lineId)}/match`,
    { method: "POST", body: JSON.stringify({ payment_entry: paymentEntry }) },
  );
}

/** Clear one statement line's match. */
export async function unmatchLine(lineId: string): Promise<{ line: StatementLine }> {
  return callModuleRoute<{ line: StatementLine }>(
    `${BASE}/statement-lines/${encodeURIComponent(lineId)}/unmatch`,
    { method: "POST" },
  );
}

/** Create a payment from one statement line. */
export async function createPaymentFromLine(
  lineId: string,
  input: { party?: string } = {},
): Promise<CreatedPayment> {
  return postOnce<CreatedPayment>(
    `${BASE}/statement-lines/${encodeURIComponent(lineId)}/create-payment`,
    input,
  );
}

/** Import a mapped CSV statement batch (idempotent by file hash). */
export async function importStatement(input: StatementImportInput): Promise<StatementImportResult> {
  return callModuleRoute<StatementImportResult>(`${BASE}/statements/import`, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

/** Delete a statement with its lines; refused while one of them has a payment. */
export async function deleteStatement({ id, version }: StatementRef): Promise<void> {
  await callModuleRoute(resourcePath("payments.BankStatement", `/${encodeURIComponent(id)}`), {
    method: "DELETE",
    body: JSON.stringify({ version }),
  });
}

/** Record and submit a payment against a submitted invoice. */
export async function registerPayment(
  invoiceEntity: string,
  invoiceId: string,
  input: RegisterPaymentInput,
): Promise<RegisterPaymentResult> {
  return postOnce<RegisterPaymentResult>(
    `${BASE}/invoices/${encodeURIComponent(invoiceEntity)}/${encodeURIComponent(invoiceId)}/register-payment`,
    input,
  );
}
