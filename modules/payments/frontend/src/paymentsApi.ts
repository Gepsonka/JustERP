/**
 * Typed client for the payments module (issue #61).
 *
 * Mutations go through the stable `api_prefix` (`/api/v1/payments/...`)
 * via `callModuleRoute`, which carries the session token and turns a
 * problem response into an Error with the server's message. Generic
 * reads (bank accounts, chart accounts) use the resource API so grants
 * and field permissions apply exactly like every other screen.
 */
import { callModuleRoute } from "@justerp/engine";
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

/** Statement header returned with the reconciliation data. */
export interface StatementDocument {
  id: string;
  name: string;
  bank_account: string;
  statement_date: string;
  opening_balance: string;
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
    gl_balance: string;
    statement_closing_balance: string;
    difference: string;
    unmatched_amount: string;
  };
}

/** Result of a CSV statement import. */
export interface StatementImportResult {
  statement: StatementDocument;
  created: boolean;
  line_count: number;
}

/** Input for one CSV statement import. */
export interface StatementImportInput {
  bank_account: string;
  statement_date: string;
  opening_balance: string;
  closing_balance: string;
  currency_code?: string;
  csv_text: string;
  mapping: Record<string, string>;
  delimiter?: string;
  date_format?: string;
  source_file_name?: string;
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

/** One payment returned by the register action. */
export interface RegisterPaymentResult {
  payment: { id: string; name: string; version: number };
  invoice: Record<string, unknown>;
}

/** The payment created from a statement line. */
export interface CreatedPayment {
  payment: { id: string; name: string; version: number };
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
    resourcePath("accounting.Account", `?${params.toString()}`),
    { method: "GET", signal },
  );
  return result.items.map((item) => ({
    id: String(item["id"]),
    label: String(item["account_name"] ?? ""),
    name: String(item["account_code"] ?? ""),
  }));
}

/** Display title of one chart account id. */
export async function loadAccountLabel(id: string): Promise<string | null> {
  try {
    const doc = await callModuleRoute<Record<string, unknown>>(
      resourcePath(`accounting.Account/${encodeURIComponent(id)}`),
      { method: "GET" },
    );
    return `${String(doc["account_code"] ?? "")} ${String(doc["account_name"] ?? "")}`.trim();
  } catch {
    return null;
  }
}

/** Bank account search for the LinkWidget. */
export async function searchBankAccounts(
  query: string,
  signal: AbortSignal,
): Promise<LinkOption[]> {
  const params = new URLSearchParams({ q: query, limit: "20" });
  const result = await callModuleRoute<{ items: BankAccountDocument[] }>(
    resourcePath("payments.BankAccount", `?${params.toString()}`),
    { method: "GET", signal },
  );
  return result.items.map((item) => ({
    id: item.id,
    label: item.bank_name,
    name: item.account_number ?? item.iban ?? "",
  }));
}

/** Display title of one bank account id. */
export async function loadBankAccountLabel(id: string): Promise<string | null> {
  try {
    const doc = await callModuleRoute<BankAccountDocument>(
      resourcePath(`payments.BankAccount/${encodeURIComponent(id)}`),
      { method: "GET" },
    );
    return doc.bank_name;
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
  input: { party?: string; submit?: boolean } = {},
): Promise<CreatedPayment> {
  return callModuleRoute<CreatedPayment>(
    `${BASE}/statement-lines/${encodeURIComponent(lineId)}/create-payment`,
    { method: "POST", body: JSON.stringify(input) },
  );
}

/** Import a mapped CSV statement batch (idempotent by file hash). */
export async function importStatement(input: StatementImportInput): Promise<StatementImportResult> {
  return callModuleRoute<StatementImportResult>(`${BASE}/statements/import`, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

/** Record and submit a payment against a submitted invoice. */
export async function registerPayment(
  invoiceEntity: string,
  invoiceId: string,
  input: RegisterPaymentInput,
): Promise<RegisterPaymentResult> {
  return callModuleRoute<RegisterPaymentResult>(
    `${BASE}/invoices/${encodeURIComponent(invoiceEntity)}/${encodeURIComponent(invoiceId)}/register-payment`,
    { method: "POST", body: JSON.stringify(input) },
  );
}
