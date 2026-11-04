/**
 * Report result table (issue #53): the accessible text alternative every
 * chart needs. Grouped payloads render one row per group with all
 * measures; table payloads render the selected columns.
 */
import type { JSX } from "react";
import { useI18n } from "@justerp/engine";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@justerp/ui";
import type { ReportPayload } from "./reportingApi.js";

export function ReportResultTable({
  payload,
  title,
  measureLabels,
}: {
  payload: ReportPayload;
  title: string;
  measureLabels?: string[];
}): JSX.Element {
  const { t } = useI18n();
  if ((payload.groups ?? []).length > 0) {
    const measureCount = Math.max(1, payload.groups?.[0]?.values?.length ?? 1);
    return (
      <Table aria-label={title}>
        <TableHeader>
          <TableRow>
            <TableHead>{t("reporting.table.group")}</TableHead>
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
            <TableRow key={group.key ?? "null"}>
              <TableCell>{group.label}</TableCell>
              {(group.values ?? [group.value]).map((value, index) => (
                <TableCell key={index}>{value === null ? "—" : String(value)}</TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    );
  }
  return (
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
          <TableRow key={index}>
            {payload.columns.map((column) => (
              <TableCell key={column.name}>
                {row[column.name] === null || row[column.name] === undefined
                  ? "—"
                  : String(row[column.name])}
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
