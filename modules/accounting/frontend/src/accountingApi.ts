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

function authHeaders(extra?: HeadersInit): HeadersInit {
  const token = useSessionStore.getState().accessToken;
  return {
    ...(extra ?? {}),
    ...(token !== null && token !== undefined && token.length > 0
      ? { authorization: `Bearer ${token}` }
      : {}),
  };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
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

async function resourceRequest<T>(path: string, init?: RequestInit): Promise<T> {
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
