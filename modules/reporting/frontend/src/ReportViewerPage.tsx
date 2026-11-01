/**
 * Report viewer page (issue #53): runs a saved report or a query report
 * with the viewer's permissions, toggles table and chart, and exports
 * through the run-job endpoints (CSV, XLSX; PDF is gated server-side on
 * the printing feature). Query parameters render as a small form from
 * the report's declared types.
 */
import { useCallback, useEffect, useState, type JSX } from "react";
import { useParams } from "react-router-dom";
import { BarChart3, Download, Table2 } from "lucide-react";
import { useI18n } from "@justerp/engine";
import { Button, Input, Label } from "@justerp/ui";
import {
  fetchQueryReports,
  fetchRunDownload,
  fetchRunStatus,
  runQueryReport,
  runSavedReport,
  startRun,
  type QueryReport,
  type ReportPayload,
} from "./reportingApi.js";
import { NumberCard, ReportChart, type ReportChartKind } from "./ReportChart.js";
import { ReportResultTable } from "./ReportResultTable.js";

function downloadHref(url: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

export function ReportViewerPage(): JSX.Element {
  const { t } = useI18n();
  const params = useParams();
  const reportId = params.id;
  const key = params.key;
  const [catalog, setCatalog] = useState<QueryReport | null>(null);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [payload, setPayload] = useState<ReportPayload | null>(null);
  const [view, setView] = useState<"table" | ReportChartKind>("table");
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    if (key === undefined) return;
    let cancelled = false;
    fetchQueryReports()
      .then((reports) => {
        if (!cancelled) setCatalog(reports.find((item) => item.key === key) ?? null);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [key]);

  const run = useCallback(async () => {
    setRunning(true);
    setError(null);
    try {
      const parsed: Record<string, unknown> = {};
      for (const [name, raw] of Object.entries(paramValues)) {
        parsed[name] = raw === "" ? null : raw;
      }
      if (reportId !== undefined) {
        setPayload(await runSavedReport(reportId, parsed));
      } else if (key !== undefined) {
        setPayload(await runQueryReport(key, parsed));
      }
    } catch (err) {
      setPayload(null);
      setError(err instanceof Error ? err.message : "Run failed");
    } finally {
      setRunning(false);
    }
  }, [reportId, key, paramValues]);

  useEffect(() => {
    void run();
  }, [run]);

  async function exportFile(format: "csv" | "xlsx" | "pdf"): Promise<void> {
    setExporting(true);
    setError(null);
    try {
      const started = await startRun({
        kind: "export",
        format,
        report_id: reportId,
        query_name: key,
        params: paramValues,
      });
      for (let attempt = 0; attempt < 60; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const status = await fetchRunStatus(started.run_id);
        if (status.status === "done") {
          const { download_url } = await fetchRunDownload(started.run_id);
          downloadHref(download_url);
          return;
        }
        if (status.status === "failed") {
          setError(status.error ?? "Export failed");
          return;
        }
      }
      setError("Export timed out — check the run status later.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Export failed");
    } finally {
      setExporting(false);
    }
  }

  const title = catalog?.title ?? (reportId !== undefined ? "Report" : (key ?? "Report"));
  const chartKind: ReportChartKind | null =
    view === "table" || (payload?.groups ?? []).length === 0 ? null : view;

  return (
    <main aria-labelledby="viewer-title" className="space-y-4 p-6">
      <h1 id="viewer-title" className="text-2xl font-semibold">
        {title}
      </h1>
      {catalog !== null && catalog.parameters.length > 0 && (
        <form
          aria-label={t("reporting.viewer.parameters")}
          className="grid gap-2 md:grid-cols-3"
          onSubmit={(event) => {
            event.preventDefault();
            void run();
          }}
        >
          {catalog.parameters.map((parameter) => (
            <div key={parameter.name} className="space-y-1">
              <Label htmlFor={`param-${parameter.name}`}>{parameter.name}</Label>
              <Input
                id={`param-${parameter.name}`}
                value={paramValues[parameter.name] ?? ""}
                onChange={(event) =>
                  setParamValues((previous) => ({
                    ...previous,
                    [parameter.name]: event.target.value,
                  }))
                }
                placeholder={parameter.required ? "required" : "optional"}
              />
            </div>
          ))}
        </form>
      )}
      <div
        className="flex flex-wrap gap-2"
        role="toolbar"
        aria-label={t("reporting.viewer.actions")}
      >
        <Button variant={view === "table" ? "default" : "outline"} onClick={() => setView("table")}>
          <Table2 className="size-4" aria-hidden />
          {t("reporting.viewer.table")}
        </Button>
        {(["bar", "line", "pie"] as const).map((kind) => (
          <Button
            key={kind}
            variant={view === kind ? "default" : "outline"}
            onClick={() => setView(kind)}
            disabled={(payload?.groups ?? []).length === 0}
          >
            <BarChart3 className="size-4" aria-hidden />
            {t(`reporting.viewer.${kind}`)}
          </Button>
        ))}
        <Button
          variant="outline"
          onClick={() => void exportFile("csv")}
          disabled={exporting || running}
        >
          <Download className="size-4" aria-hidden />
          {t("reporting.viewer.export_csv")}
        </Button>
        <Button
          variant="outline"
          onClick={() => void exportFile("xlsx")}
          disabled={exporting || running}
        >
          <Download className="size-4" aria-hidden />
          {t("reporting.viewer.export_xlsx")}
        </Button>
      </div>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {payload !== null && chartKind === null && (
        <ReportResultTable payload={payload} title={title} />
      )}
      {payload !== null && chartKind !== null && (
        <ReportChart payload={payload} kind={chartKind} title={title} />
      )}
      {payload !== null && (payload.groups ?? []).length === 0 && payload.rows.length > 0 && (
        <NumberCard title={title} figure={totalOf(payload)} />
      )}
    </main>
  );
}

function totalOf(payload: ReportPayload): number | string | null {
  const row = payload.rows[0];
  const firstColumn = payload.columns[0]?.name;
  if (row === undefined || firstColumn === undefined) return null;
  const value = row[firstColumn];
  return typeof value === "number" || typeof value === "string" ? value : null;
}
