/**
 * Shared card shell for the ERP chart cards (issue 178).
 *
 * One place for the loading skeleton, the error state with retry, the calm
 * empty state, the accessible summary (`aria-describedby`) and the `Show
 * data` toggle that renders the underlying values as a real table — the
 * keyboard path wherever recharts point focus falls short.
 */
import { ChartColumn } from "lucide-react";
import * as React from "react";
import { cn } from "../../cn.js";
import { useUiText } from "../../text.js";
import { Button } from "../ui/button.js";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../ui/card.js";
import { Skeleton } from "../ui/skeleton.js";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../ui/table.js";
import {
  drawnData,
  formatChartValue,
  summarizeChartData,
  type ChartCardProps,
  type ChartDatum,
  type DrawnDatum,
} from "./types.js";

export interface ChartCardShellSlots {
  /** Rendered only when there is something to draw. */
  children: (args: { data: DrawnDatum[]; summaryId: string }) => React.ReactNode;
}

/** Heading, states, summary and data table shared by every chart card. */
export function ChartCardShell({
  title,
  description,
  data,
  loading = false,
  error = null,
  onRetry,
  format = "number",
  formatOptions,
  summary,
  className,
  children,
}: ChartCardProps & ChartCardShellSlots): React.JSX.Element {
  const { t } = useUiText();
  const [showData, setShowData] = React.useState(false);
  const summaryId = React.useId();
  const summaryText = summary ?? summarizeChartData(title, data ?? [], format, formatOptions, t);
  const empty = data?.length === 0;
  const drawn = drawnData(data ?? []);

  return (
    <Card className={cn(className)}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {description === undefined ? null : <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent>
        <p id={summaryId} className="sr-only">
          {loading ? t("ui.chart.loading", { title }) : summaryText}
        </p>
        {loading ? (
          <div
            role="status"
            aria-label={t("ui.chart.loading_label", { title })}
            className="space-y-2"
          >
            <Skeleton className="h-40 w-full" />
            <Skeleton className="h-4 w-2/3" />
          </div>
        ) : // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
        error !== null && error !== undefined ? (
          <div role="alert" className="space-y-2 py-6 text-center">
            <p className="text-sm text-muted-foreground">{error}</p>
            {onRetry === undefined ? null : (
              <Button variant="outline" size="sm" onClick={onRetry}>
                {t("ui.chart.retry")}
              </Button>
            )}
          </div>
        ) : empty || data === undefined ? (
          <div className="flex flex-col items-center gap-2 py-10 text-center">
            <ChartColumn aria-hidden="true" className="size-8 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">{t("ui.chart.empty")}</p>
          </div>
        ) : (
          <div aria-describedby={summaryId}>
            {drawn.length > 0 ? children({ data: drawn, summaryId }) : null}
            <div className="mt-2 flex justify-end">
              <Button
                variant="ghost"
                size="sm"
                aria-expanded={showData}
                onClick={() => setShowData((visible) => !visible)}
              >
                {t(showData ? "ui.chart.hide_data" : "ui.chart.show_data")}
              </Button>
            </div>
            {showData ? <ChartDataTable data={data} format={format} title={title} /> : null}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** The text alternative: underlying values as a real table. */
export function ChartDataTable({
  data,
  format = "number",
  title,
  formatOptions,
}: {
  data: ChartDatum[];
  format?: "number" | "currency" | "percent";
  title: string;
  formatOptions?: { currency?: string; locale?: string };
}): React.JSX.Element {
  const { t } = useUiText();
  return (
    <Table>
      <caption className="sr-only">{t("ui.chart.caption", { title })}</caption>
      <TableHeader>
        <TableRow>
          <TableHead>{t("ui.chart.group")}</TableHead>
          <TableHead className="text-right">{t("ui.chart.value")}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {data.map((item) => (
          <TableRow key={item.key ?? item.label}>
            <TableCell>
              {item.label}
              {item.other === true ? (
                <span className="text-muted-foreground"> {t("ui.chart.other")}</span>
              ) : null}
            </TableCell>
            <TableCell className="text-right tabular-nums">
              {item.value === null
                ? "—"
                : (item.text ?? formatChartValue(item.value, format, formatOptions))}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
