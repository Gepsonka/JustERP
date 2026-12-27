/**
 * Amounts in several currencies (issue #539): a grouped report has one line
 * per group and currency, and nothing here puts two currencies together.
 */
import type { ReportGroup, ReportPayload } from "./reportingApi.js";

/** The currency of a line; `null` for the records without one. */
export type CurrencyCode = string | null;

/** A figure of a number card; without a `currency` when the report has none. */
export interface Figure {
  value: number | string | null;
  currency?: CurrencyCode;
}

/** The currencies of a report, the most used first; none for a report without amounts. */
export function currenciesOf(payload: ReportPayload): CurrencyCode[] {
  return (payload.currencies ?? []).map((item) => item.currency);
}

/** The one currency of all amounts, which is then said once and not in every line. */
export function onlyCurrency(payload: ReportPayload): string | undefined {
  const [first, ...more] = currenciesOf(payload);
  return more.length === 0 && typeof first === "string" ? first : undefined;
}

/** The report with the lines in one currency. */
export function inCurrency(payload: ReportPayload, currency: CurrencyCode): ReportPayload {
  return {
    ...payload,
    groups: (payload.groups ?? []).filter((group) => group.currency === currency),
  };
}

/** Whether the first measure, which cards and charts show, has the currency of its line. */
export function showsAmounts(payload: ReportPayload): boolean {
  return payload.measures?.[0]?.currency === "field";
}

/** The first group's figures, one per currency. */
export function figuresOf(payload: ReportPayload): Figure[] {
  const groups = payload.groups ?? [];
  const [first] = groups;
  if (first === undefined) return [];
  const same = (group: ReportGroup): boolean =>
    group.key === first.key && group.other === first.other;
  return groups.filter(same).map((group) => ({
    value: group.value,
    ...("currency" in group ? { currency: group.currency } : {}),
  }));
}

/** Fields whose currency is not the one of the line: the company's, or not known. */
export function notedFields(payload: ReportPayload, kind: "company" | "unknown"): string[] {
  const fields = (payload.measures ?? [])
    .filter((item) => item.currency === kind)
    .map((item) => item.field ?? "");
  return [...new Set(fields)];
}
