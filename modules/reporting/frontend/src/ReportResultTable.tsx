/**
 * Report result table (issue #53): the accessible text alternative every
 * chart needs. Grouped payloads render one row per group with all
 * measures; table payloads render the selected columns.
 */
import { formatDateTime, useI18n } from "@justerp/engine";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@justerp/ui";
import type { JSX } from "react";
import { currenciesOf, onlyCurrency } from "./currencies.js";
import { CurrencyNotes } from "./CurrencyViews.js";
import { cutOff, type ReportPayload } from "./reportingApi.js";

/** A moment as the API writes it: with a time and an offset. */
const MOMENT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

function cellText(value: unknown, language: string): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string" && MOMENT.test(value)) return formatDateTime(value, language);
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- a cell holds JSON scalars
  return String(value);
}

export function ReportResultTable({
  payload,
  title,
  measureLabels,
}: {
  payload: ReportPayload;
  title: string;
  measureLabels?: string[];
}): JSX.Element {
  const { t, language } = useI18n();
  if ((payload.groups ?? []).length > 0) {
    const measureCount = Math.max(1, payload.groups?.[0]?.values?.length ?? 1);
    // One currency is in the headings of the measures.
    const perLine = currenciesOf(payload).length > 0 && onlyCurrency(payload) === undefined;
    return (
      <>
        <CurrencyNotes payload={payload} />
        <Table aria-label={title}>
          <TableHeader>
            <TableRow>
              <TableHead>{t("reporting.table.group")}</TableHead>
              {perLine && <TableHead>{t("reporting.currency.label")}</TableHead>}
              {Array.from({ length: measureCount }, (_, index) => (
                <TableHead key={index}>
                  {measureLabels?.[index] ??
                    `${t("reporting.table.value")}${measureCount > 1 ? ` ${index + 1}` : ""}`}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {(payload.groups ?? []).map((group) => (
              <TableRow key={`${group.key ?? "null"} ${group.currency ?? ""}`}>
                <TableCell>{group.label}</TableCell>
                {perLine && <TableCell>{group.currency ?? t("reporting.currency.none")}</TableCell>}
                {(group.values ?? [group.value]).map((value, index) => (
                  // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                  <TableCell key={index}>{value === null ? "—" : String(value)}</TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </>
    );
  }
  const cut = cutOff(payload);
  return (
    <>
      {cut !== null && (
        <p className="text-sm text-muted-foreground">
          {t("reporting.table.cut_off", { shown: cut[0], total: cut[1] })}
        </p>
      )}
      <Table aria-label={title}>
        <TableHeader>
          <TableRow>
            {payload.columns.map((column) => (
              <TableHead key={column.name}>{column.label}</TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {payload.rows.map((row, index) => (
            // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
            <TableRow key={index}>
              {payload.columns.map((column) => (
                <TableCell key={column.name}>{cellText(row[column.name], language)}</TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </>
  );
}
