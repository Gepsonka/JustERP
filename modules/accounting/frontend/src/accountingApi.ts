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

async function resourceRequest<T>(path: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { headers: authHeaders() });
  } catch (error) {
    throw new ApiError(0, `Network error: ${String(error)}`);
  }
  if (res.status === 401) throw new ApiError(401, "Session expired — please sign in again");
  if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
  return (await res.json()) as T;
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
