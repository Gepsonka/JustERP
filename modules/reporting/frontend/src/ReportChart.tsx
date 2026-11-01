/**
 * Report viewer chart (issue #53): grouped payloads render through the
 * shared `@justerp/ui` chart cards (Recharts, theme tokens, data table
 * included), never a bespoke SVG. Ungrouped payloads aggregate locally
 * to a single total for number cards; charts need a group by.
 */
import type { JSX } from "react";
import { BarChartCard, DonutChartCard, LineChartCard } from "@justerp/ui";
import { toChartData, type ReportPayload } from "./reportingApi.js";

export type ReportChartKind = "bar" | "line" | "pie";

export function ReportChart({
  payload,
  kind,
  title,
}: {
  payload: ReportPayload;
  kind: ReportChartKind;
  title: string;
}): JSX.Element | null {
  const data = toChartData(payload);
  if (data.length === 0) return null;
  if (kind === "pie") {
    return <DonutChartCard title={title} data={data} />;
  }
  if (kind === "line") {
    return <LineChartCard title={title} data={data} />;
  }
  return <BarChartCard title={title} data={data} />;
}

/**
 * Accessible number card: the figure as text (never colour alone), with
 * the report title as its accessible name.
 */
import { Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";

export function NumberCard({
  title,
  figure,
}: {
  title: string;
  figure: number | string | null;
}): JSX.Element {
  return (
    <Card aria-label={title}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent>
        <p className="text-3xl font-semibold" aria-live="polite">
          {figure === null || figure === undefined ? "—" : String(figure)}
        </p>
      </CardContent>
    </Card>
  );
}
