/**
 * Typed client for the accounting module API (issue #59).
 *
 * Shapes mirror `erp_accounting.api` (served at the stable `api_prefix`
 * `/api/v1/accounting/...`): trial balance and account balances. The
 * chart itself reads through the generic resource list
 * (`/api/v1/resource/accounting.Account`), so the tree and the generic
 * forms can never disagree. The shell owns auth — the bearer token comes
 * from the session store exactly like the notifications module client.
 */
import { ApiError, useSessionStore } from "@justerp/engine";
import type { LinkOption } from "@justerp/ui";

/** Stable module mount (manifest `api_prefix`, issue #59). */
const BASE = "/api/v1/accounting";

/** One chart node as the generic resource API returns it. */
export interface AccountDocument {
  id: string;
  name: string;
  account_code: string;
  account_name: string;
  root_type: string;
  account_type: string;
  parent_account: string | null;
  is_group: boolean;
  currency: string | null;
  disabled: boolean;
}

/** Generic list page (the chart fits one page; paging continues below). */
export interface AccountListResponse {
  items: AccountDocument[];
  next_cursor: string | null;
}

/** One trial-balance row (`GET /api/v1/accounting/trial_balance`). */
export interface TrialBalanceRow {
  account: string;
  account_code: string;
  account_name: string;
  root_type: string;
  account_type: string;
  debit: string;
  credit: string;
}

/** Trial balance with agreeing column totals. */
export interface TrialBalanceResponse {
  rows: TrialBalanceRow[];
  total_debit: string;
  total_credit: string;
}

/** Net and subtree balances (`GET /api/v1/accounting/balance`). */
export interface BalanceResponse {
  account: string;
  balance: string;
  subtree_balance: string;
}

/** One period with its closing state (`GET /api/v1/accounting/years/{id}/status`). */
export interface FiscalPeriodStatus {
  id: string;
  period_name: string;
  start_date: string;
  end_date: string;
  is_closed: boolean;
}

/** A fiscal year with its closing state and periods. */
export interface FiscalYearStatus {
  id: string;
  year_name: string;
  start_date: string;
  end_date: string;
  is_closed: boolean;
  closed_by: string | null;
  closed_at: string | null;
  periods: FiscalPeriodStatus[];
}

/** Plain-object headers only: they are spread into the merged header object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = useSessionStore.getState().accessToken;
  return {
    ...(extra ?? {}),

    ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
  };
}

async function request<T>(path: string, init?: ApiRequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, { ...init, headers: authHeaders(init?.headers) });
  } catch (error) {
    throw new ApiError(0, `Network error: ${String(error)}`);
  }
  if (res.status === 401) throw new ApiError(401, "Session expired — please sign in again");
  if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
  return (await res.json()) as T;
}

async function resourceRequest<T>(path: string, init?: ApiRequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers: authHeaders(init?.headers) });
  } catch (error) {
    throw new ApiError(0, `Network error: ${String(error)}`);
  }
  if (res.status === 401) throw new ApiError(401, "Session expired — please sign in again");
  if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
  return (await res.json()) as T;
}

/** Account options for the retained-earnings picker (generic link search). */
export async function searchAccounts(query: string, signal: AbortSignal): Promise<LinkOption[]> {
  const params = new URLSearchParams({ q: query, limit: "20" });
  const result = await resourceRequest<{ items: AccountDocument[] }>(
    `/api/v1/resource/accounting.Account/search?${params.toString()}`,
    { signal },
  );
  return result.items.map((item) => ({
    id: item.id,
    label: item.account_name,
    name: item.account_code,
  }));
}

/** Display title of one account id for the picker trigger. */
export async function loadAccountLabel(id: string, signal: AbortSignal): Promise<string | null> {
  try {
    const doc = await resourceRequest<AccountDocument>(
      `/api/v1/resource/accounting.Account/${encodeURIComponent(id)}`,
      { signal },
    );
    return `${doc.account_code} ${doc.account_name}`;
  } catch {
    return null;
  }
}

/** List chart accounts (one page; the chart is small enough to page through). */
export async function listAccounts(cursor?: string | null): Promise<AccountListResponse> {
  const query = new URLSearchParams({ limit: "100", order_by: "account_code" });
  if (cursor !== undefined && cursor !== null) query.set("cursor", cursor);
  return resourceRequest<AccountListResponse>(
    `/api/v1/resource/accounting.Account?${query.toString()}`,
  );
}

/** Trial balance, optionally as of a date or for one fiscal year. */
export async function fetchTrialBalance(options?: {
  asOf?: string;
  fiscalYear?: string;
}): Promise<TrialBalanceResponse> {
  const query = new URLSearchParams();
  if (options?.asOf !== undefined) query.set("as_of", options.asOf);
  if (options?.fiscalYear !== undefined) query.set("fiscal_year", options.fiscalYear);
  const suffix = query.toString();
  return request<TrialBalanceResponse>(`/trial_balance${suffix ? `?${suffix}` : ""}`);
}

/** Net and subtree balances of one account. */
export async function fetchBalance(account: string): Promise<BalanceResponse> {
  return request<BalanceResponse>(`/balance?account=${encodeURIComponent(account)}`);
}

async function post<T>(path: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      method: "POST",
      headers: authHeaders({ "content-type": "application/json" }),
    });
  } catch (error) {
    throw new ApiError(0, `Network error: ${String(error)}`);
  }
  if (res.status === 401) throw new ApiError(401, "Session expired — please sign in again");
  if (!res.ok) {
    let detail = `Request failed: ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: unknown; title?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (typeof body.title === "string") detail = body.title;
    } catch {
      /* keep the status fallback */
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

/** Closing state of one year with its periods. */
export async function fetchYearStatus(yearId: string): Promise<FiscalYearStatus> {
  return request<FiscalYearStatus>(`/years/${encodeURIComponent(yearId)}/status`);
}

/** Generate the monthly periods of a year (idempotent). */
export async function generatePeriods(fiscalYear: string): Promise<string[]> {
  return post<string[]>(`/periods/generate?fiscal_year=${encodeURIComponent(fiscalYear)}`);
}

/** Close one period (every earlier period closes first). */
export async function closePeriod(periodId: string): Promise<{ id: string; is_closed: boolean }> {
  return post(`/periods/${encodeURIComponent(periodId)}/close`);
}

/** Reopen one closed period. */
export async function reopenPeriod(periodId: string): Promise<{ id: string; is_closed: boolean }> {
  return post(`/periods/${encodeURIComponent(periodId)}/reopen`);
}

/** Close a fiscal year with a closing journal into retained earnings. */
export async function closeYear(
  yearId: string,
  retainedEarningsAccount: string,
): Promise<{ fiscal_year: string; closing_entry: string | null; is_closed: boolean }> {
  return post(
    `/years/${encodeURIComponent(yearId)}/close?retained_earnings_account=${encodeURIComponent(retainedEarningsAccount)}`,
  );
}

/** Reopen a closed fiscal year (optionally cancelling its closing journal). */
export async function reopenYear(
  yearId: string,
  cancelClosingEntry = false,
): Promise<{ fiscal_year: string; closing_entry: string | null; is_closed: boolean }> {
  return post(
    `/years/${encodeURIComponent(yearId)}/reopen?cancel_closing_entry=${cancelClosingEntry ? "true" : "false"}`,
  );
}

/** One statement column: a period range or a balance-sheet as-of date. */
export interface StatementPeriod {
  label: string;
  label_code?: "as_of" | "date" | "range";
  label_args?: Record<string, string>;
  start_date: string | null;
  end_date: string;
}

/** Change of a line from the previous column. */
export interface StatementChange {
  absolute: string;
  percent: string | null;
}

/** Statement request options shared by every statement and its CSV export. */
export interface StatementQuery {
  fiscalYear?: string | null;
  fiscalPeriod?: string | null;
  fromDate?: string | null;
  toDate?: string | null;
  asOf?: string | null;
  compare?: "previous_period" | "previous_year" | "" | null;
  periods?: string[] | null;
}

/** One trial-balance row with opening, movement and closing values. */
export interface TrialBalanceStatementRow {
  account: string;
  account_code: string;
  account_name: string;
  root_type: string;
  account_type: string;
  parent_account: string | null;
  is_group: boolean;
  depth: number;
  opening_debit: string[];
  opening_credit: string[];
  period_debit: string[];
  period_credit: string[];
  period_net: string[];
  closing_debit: string[];
  closing_credit: string[];
  closing_net: string[];
  changes: (StatementChange | null)[];
}

/** Trial balance response with reconciled column totals. */
export interface TrialBalanceStatementResponse {
  kind: "trial_balance";
  /** Whether the caller may download it (the `export` right on the ledger). */
  can_export: boolean;
  currency: string | null;
  columns: StatementPeriod[];
  rows: TrialBalanceStatementRow[];
  total_opening_debit: string[];
  total_opening_credit: string[];
  total_period_debit: string[];
  total_period_credit: string[];
  total_closing_debit: string[];
  total_closing_credit: string[];
}

/** One profit-and-loss account or group. */
export interface ProfitAndLossRow {
  account: string;
  account_code: string;
  account_name: string;
  root_type: string;
  account_type: string;
  parent_account: string | null;
  is_group: boolean;
  depth: number;
  amounts: string[];
  changes: (StatementChange | null)[];
}

/** Profit and loss with income, expense and net totals. */
export interface ProfitAndLossStatementResponse {
  kind: "profit_loss";
  /** Whether the caller may download it (the `export` right on the ledger). */
  can_export: boolean;
  currency: string | null;
  columns: StatementPeriod[];
  rows: ProfitAndLossRow[];
  income_total: string[];
  expense_total: string[];
  net_profit: string[];
  net_profit_changes: (StatementChange | null)[];
}

/** One balance-sheet account, group or the computed earnings line. */
export interface BalanceSheetRow {
  account: string | null;
  account_code: string | null;
  account_name: string;
  root_type: string;
  account_type: string;
  parent_account: string | null;
  is_group: boolean;
  depth: number;
  amounts: string[];
  changes: (StatementChange | null)[];
  synthetic: string | null;
}

/** Balance sheet with the accounting equation check. */
export interface BalanceSheetStatementResponse {
  kind: "balance_sheet";
  /** Whether the caller may download it (the `export` right on the ledger). */
  can_export: boolean;
  currency: string | null;
  columns: StatementPeriod[];
  rows: BalanceSheetRow[];
  total_assets: string[];
  total_liabilities: string[];
  total_equity: string[];
  current_earnings: string[];
  prior_unclosed_earnings: string[];
  difference: string[];
  balanced: boolean;
}

/** The source voucher of one ledger row. */
export interface DrillDownVoucher {
  entity: string | null;
  id: string | null;
  name: string | null;
}

/** One ledger row behind a statement line. */
export interface DrillDownEntry {
  id: string;
  posting_date: string;
  account: string;
  account_code: string;
  account_name: string;
  root_type: string;
  debit: string;
  credit: string;
  transaction_currency: string | null;
  transaction_amount: string | null;
  exchange_rate: string | null;
  party_type: string | null;
  party: string | null;
  remarks: string | null;
  is_reversal: boolean;
  voucher: DrillDownVoucher;
}

/** A page of ledger entries with whole-set totals. */
export interface DrillDownResponse {
  account: string;
  account_code: string;
  account_name: string;
  root_type: string;
  is_group: boolean;
  from_date: string | null;
  to_date: string | null;
  total: number;
  offset: number;
  limit: number;
  total_debit: string;
  total_credit: string;
  net: string;
  statement_amount: string;
  exclude_closing: boolean;
  items: DrillDownEntry[];
}

/** Drill-down options: the account, the statement range and the page. */
export interface DrillDownQuery {
  account: string;
  fromDate?: string | null;
  toDate?: string | null;
  limit?: number;
  offset?: number;
  excludeClosing?: boolean;
}

function putOptional(params: URLSearchParams, key: string, value: string | null | undefined): void {
  const trimmed = value?.trim();
  if (trimmed !== undefined && trimmed !== "") params.set(key, trimmed);
}

/** Query string for one statement; blank optional inputs are omitted. */
export function statementSearch(options: StatementQuery = {}): string {
  const params = new URLSearchParams();
  putOptional(params, "fiscal_year", options.fiscalYear);
  putOptional(params, "fiscal_period", options.fiscalPeriod);
  putOptional(params, "from_date", options.fromDate);
  putOptional(params, "to_date", options.toDate);
  putOptional(params, "as_of", options.asOf);
  putOptional(params, "compare", options.compare);
  for (const period of options.periods ?? []) {
    const trimmed = period.trim();
    if (trimmed !== "") params.append("periods", trimmed);
  }
  return params.toString();
}

function statementPath(
  kind: "trial_balance" | "profit_loss" | "balance_sheet",
  query = "",
): string {
  return `/statements/${kind}${query ? `?${query}` : ""}`;
}

/** Trial balance with opening, movement and closing columns. */
export async function fetchTrialBalanceStatement(
  options: StatementQuery = {},
): Promise<TrialBalanceStatementResponse> {
  return request<TrialBalanceStatementResponse>(
    statementPath("trial_balance", statementSearch(options)),
  );
}

/** Profit and loss over the requested periods. */
export async function fetchProfitLossStatement(
  options: StatementQuery = {},
): Promise<ProfitAndLossStatementResponse> {
  return request<ProfitAndLossStatementResponse>(
    statementPath("profit_loss", statementSearch(options)),
  );
}

/** Balance sheet at the requested as-of dates. */
export async function fetchBalanceSheetStatement(
  options: StatementQuery = {},
): Promise<BalanceSheetStatementResponse> {
  return request<BalanceSheetStatementResponse>(
    statementPath("balance_sheet", statementSearch(options)),
  );
}

/** Paged ledger entries behind one statement line. */
export async function fetchDrillDown(options: DrillDownQuery): Promise<DrillDownResponse> {
  const params = new URLSearchParams({
    account: options.account,
    limit: String(options.limit ?? 50),
    offset: String(options.offset ?? 0),
  });
  putOptional(params, "from_date", options.fromDate);
  putOptional(params, "to_date", options.toDate);
  if (options.excludeClosing === true) params.set("exclude_closing", "true");
  return request<DrillDownResponse>(`/statements/drilldown?${params.toString()}`);
}

const CSV_FILENAMES = {
  trial_balance: "trial-balance.csv",
  profit_loss: "profit-and-loss.csv",
  balance_sheet: "balance-sheet.csv",
} as const;

/** Download one statement as CSV (plain endpoint, bearer token included). */
export async function downloadStatementCsv(
  kind: "trial_balance" | "profit_loss" | "balance_sheet",
  options: StatementQuery = {},
): Promise<void> {
  const query = statementSearch(options);
  let res: Response;
  try {
    res = await fetch(`${BASE}/statements/${kind}/export${query ? `?${query}` : ""}`, {
      headers: authHeaders(),
    });
  } catch (error) {
    throw new ApiError(0, `Network error: ${String(error)}`);
  }
  if (res.status === 401) throw new ApiError(401, "Session expired — please sign in again");
  if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = CSV_FILENAMES[kind];
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** One fiscal year row from the generic resource list. */
export interface FiscalYearOption {
  id: string;
  year_name: string;
  start_date: string;
  end_date: string;
}

/** One fiscal period row from the generic resource list. */
export interface FiscalPeriodOption {
  id: string;
  fiscal_year: string;
  period_name: string;
  start_date: string;
  end_date: string;
}

/** Fiscal years for the statement period picker. */
export async function listFiscalYears(): Promise<FiscalYearOption[]> {
  const page = await resourceRequest<{ items: FiscalYearOption[] }>(
    "/api/v1/resource/accounting.FiscalYear?limit=100&order_by=start_date",
  );
  return page.items;
}

/** The periods of one fiscal year for the statement period picker. */
export async function listFiscalPeriods(fiscalYear: string): Promise<FiscalPeriodOption[]> {
  const filters = JSON.stringify({
    field: "fiscal_year",
    op: "=",
    value: fiscalYear,
  });
  const query = new URLSearchParams({
    limit: "100",
    order_by: "start_date",
    filters,
  });
  const page = await resourceRequest<{ items: FiscalPeriodOption[] }>(
    `/api/v1/resource/accounting.FiscalPeriod?${query.toString()}`,
  );
  return page.items;
}
