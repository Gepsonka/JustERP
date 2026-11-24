import { useQuery } from "@tanstack/react-query";
import { formatCurrencyDecimal, formatDecimalString } from "@justerp/engine";
import {
  fetchBalanceSheetStatement,
  fetchDrillDown,
  fetchProfitLossStatement,
  fetchTrialBalanceStatement,
  type DrillDownQuery,
  type StatementQuery,
} from "./accountingApi.js";

/** Statement cache keys: the whole request is part of the key. */
export const statementKeys = {
  all: ["accounting", "statements"] as const,
  trial: (options: StatementQuery) => [...statementKeys.all, "trial", normalise(options)] as const,
  profit: (options: StatementQuery) =>
    [...statementKeys.all, "profit", normalise(options)] as const,
  balance: (options: StatementQuery) =>
    [...statementKeys.all, "balance", normalise(options)] as const,
  drill: (query: DrillDownQuery) =>
    [
      ...statementKeys.all,
      "drill",
      query.account,
      query.fromDate ?? "",
      query.toDate ?? "",
      String(query.limit ?? 50),
      String(query.offset ?? 0),
    ] as const,
};

/** Stable string for query keys; blank optional fields never split the cache. */
export function normalise(options: StatementQuery = {}): string {
  return JSON.stringify({
    fiscalYear: options.fiscalYear ?? "",
    fiscalPeriod: options.fiscalPeriod ?? "",
    fromDate: options.fromDate ?? "",
    toDate: options.toDate ?? "",
    asOf: options.asOf ?? "",
    compare: options.compare ?? "",
    periods: options.periods ?? [],
  });
}

/** Trial balance for the selected periods. */
export function useTrialBalanceStatement(options: StatementQuery) {
  return useQuery({
    queryKey: statementKeys.trial(options),
    queryFn: () => fetchTrialBalanceStatement(options),
  });
}

/** Profit and loss for the selected periods. */
export function useProfitLossStatement(options: StatementQuery) {
  return useQuery({
    queryKey: statementKeys.profit(options),
    queryFn: () => fetchProfitLossStatement(options),
  });
}

/** Balance sheet for the selected as-of columns. */
export function useBalanceSheetStatement(options: StatementQuery) {
  return useQuery({
    queryKey: statementKeys.balance(options),
    queryFn: () => fetchBalanceSheetStatement(options),
  });
}

/** Ledger entries behind one statement line, loaded only while open. */
export function useDrillDown(query: DrillDownQuery, enabled = true) {
  return useQuery({
    queryKey: statementKeys.drill(query),
    queryFn: () => fetchDrillDown(query),
    enabled,
  });
}

/** Local calendar date as YYYY-MM-DD (the date inputs' format). */
export function isoToday(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/** First day of the current calendar year, the default period start. */
export function isoStartOfYear(): string {
  return `${new Date().getFullYear()}-01-01`;
}

/**
 * Statement amount display: the ledger's fixed two decimals, with the
 * base currency's affixes when the backend resolved one. Works on the
 * exact decimal string — never a float.
 */
export function formatStatementMoney(
  value: string,
  currency: string | null,
  locale: string,
): string {
  if (currency !== null && currency !== "") {
    return formatCurrencyDecimal(value, currency, locale, 2);
  }
  return formatDecimalString(value, locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/** Percentage change display (the API already sends 0-100 values). */
export function formatStatementPercent(value: string, locale: string): string {
  return `${formatDecimalString(value, locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}%`;
}
