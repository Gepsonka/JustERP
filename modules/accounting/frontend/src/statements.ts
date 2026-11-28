import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  formatCurrencyDecimal,
  formatDate,
  formatDecimalString,
  formatPercentValue,
} from "@justerp/engine";
import {
  fetchBalanceSheetStatement,
  fetchDrillDown,
  fetchProfitLossStatement,
  fetchTrialBalanceStatement,
  listFiscalPeriods,
  listFiscalYears,
  type DrillDownQuery,
  type FiscalPeriodOption,
  type FiscalYearOption,
  type StatementPeriod,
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
  fiscalYears: ["accounting", "statements", "fiscal-years"] as const,
  fiscalPeriods: (year: string) => ["accounting", "statements", "fiscal-periods", year] as const,
  drill: (query: DrillDownQuery) =>
    [
      ...statementKeys.all,
      "drill",
      query.account,
      query.fromDate ?? "",
      query.toDate ?? "",
      String(query.limit ?? 50),
      String(query.offset ?? 0),
      query.excludeClosing === true ? "exclude-closing" : "all-entries",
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
    return formatCurrencyDecimal(value, currency, locale);
  }
  return formatDecimalString(value, locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/** Percentage change display (the API already sends 0-100 values). */
export function formatStatementPercent(value: string, locale: string): string {
  return formatPercentValue(value, locale);
}

/** Localized statement column label: the backend sends a stable code. */
export function statementColumnLabel(
  column: StatementPeriod,
  language: string,
  t: (key: string, args?: Record<string, unknown>) => string,
): string {
  const args = column.label_args ?? {};
  if (column.label_code === "as_of") {
    const date = args["date"] ?? column.end_date;
    return `${t("accounting.statements.as_of")} ${formatDate(date, language)}`;
  }
  if (column.label_code === "date") {
    return formatDate(args["date"] ?? column.end_date, language);
  }
  if (column.label_code === "range" && column.start_date !== null) {
    return t("accounting.statements.period_range", {
      from: formatDate(args["from"] ?? column.start_date, language),
      to: formatDate(args["to"] ?? column.end_date, language),
    });
  }
  return column.label;
}

/** How the statement page selected its periods. */
export type StatementSelectionMode = "dates" | "fiscal_year" | "fiscal_period" | "custom";

/** One statement page's full period selection state. */
export interface StatementControlValue {
  from: string;
  to: string;
  asOf: string;
  compare: "" | "previous_period" | "previous_year";
  selection: StatementSelectionMode;
  fiscalYear: string;
  fiscalPeriod: string;
  customPeriods: string;
}

/** Split a custom period list (comma, semicolon or newline separated). */
export function splitPeriods(text: string): string[] {
  return text
    .split(/[,\n;]+/)
    .map((value) => value.trim())
    .filter((value) => value !== "");
}

/** Build the API query from the page controls (blank values stay omitted). */
export function queryFromControl(
  control: StatementControlValue,
  mode: "range" | "as_of",
): StatementQuery {
  if (control.selection === "fiscal_year") {
    return { fiscalYear: control.fiscalYear, compare: control.compare };
  }
  if (control.selection === "fiscal_period") {
    return { fiscalPeriod: control.fiscalPeriod, compare: control.compare };
  }
  if (control.selection === "custom") {
    return { periods: splitPeriods(control.customPeriods) };
  }
  if (mode === "as_of") {
    return { asOf: control.asOf, compare: control.compare };
  }
  return { fromDate: control.from, toDate: control.to, compare: control.compare };
}

/** Fiscal years for the picker, fetched only while one is needed. */
export function useFiscalYears(enabled: boolean) {
  return useQuery({
    queryKey: statementKeys.fiscalYears,
    queryFn: listFiscalYears,
    enabled,
  });
}

/** The chosen year's periods for the picker. */
export function useFiscalPeriods(fiscalYear: string, enabled: boolean) {
  return useQuery({
    queryKey: statementKeys.fiscalPeriods(fiscalYear),
    queryFn: () => listFiscalPeriods(fiscalYear),
    enabled: enabled && fiscalYear !== "",
  });
}

/** Fill the picker defaults once the year/period lists arrive. */
export function useStatementDefaults(
  control: StatementControlValue,
  onChange: (next: StatementControlValue) => void,
  fiscalYears: FiscalYearOption[],
  fiscalPeriods: FiscalPeriodOption[],
): void {
  useEffect(() => {
    if (
      (control.selection === "fiscal_year" || control.selection === "fiscal_period") &&
      control.fiscalYear === "" &&
      fiscalYears.length > 0
    ) {
      onChange({ ...control, fiscalYear: fiscalYears[0]?.id ?? "" });
      return;
    }
    if (
      control.selection === "fiscal_period" &&
      control.fiscalYear !== "" &&
      control.fiscalPeriod === "" &&
      fiscalPeriods.length > 0
    ) {
      onChange({ ...control, fiscalPeriod: fiscalPeriods[0]?.id ?? "" });
    }
  }, [control, onChange, fiscalYears, fiscalPeriods]);
}
