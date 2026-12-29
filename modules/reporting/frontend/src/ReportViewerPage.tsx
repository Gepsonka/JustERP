/**
 * Report viewer page (issue #53): runs a saved report or a query report
 * with the viewer's permissions, toggles table and chart, and exports
 * through the run-job endpoints (CSV, XLSX). Query parameters render as
 * a typed form from the report's declared types; runs fire on submit
 * (never per keystroke) with the previous run aborted.
 */
import { MY_FILES_KEY, saveLink, useI18n } from "@justerp/engine";
import { Button, DateTimeWidget, Input, Label } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { BarChart3, Download, LineChart, PieChart, Table2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type JSX } from "react";
import { useParams } from "react-router-dom";
import { ReportCharts } from "./CurrencyViews.js";
import { NumberCard, type ReportChartKind } from "./ReportChart.js";
import {
  apiFetch,
  fetchQueryReports,
  measureLabelsOf,
  fetchRunDownload,
  fetchRunStatus,
  runQueryReport,
  runSavedReport,
  startRun,
  type QueryParameter,
  type ReportPayload,
} from "./reportingApi.js";
import { ReportResultTable } from "./ReportResultTable.js";

function coerceParam(
  parameter: QueryParameter,
  raw: string,
  t: (key: string, args: Record<string, unknown>) => string,
): unknown {
  if (raw === "") return null;
  if (parameter.type === "int") {
    const parsed = Number.parseInt(raw, 10);
    if (!Number.isSafeInteger(parsed) || String(parsed) !== raw.trim()) {
      throw new Error(t("reporting.viewer.param_integer", { name: parameter.name }));
    }
    return parsed;
  }
  if (parameter.type === "decimal") {
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) {
      throw new Error(t("reporting.viewer.param_number", { name: parameter.name }));
    }
    return raw;
  }
  if (parameter.type === "boolean") return raw === "true";
  return raw;
}

function ParamInput({
  parameter,
  value,
  onChange,
}: {
  parameter: QueryParameter;
  value: string;
  onChange: (value: string) => void;
}): JSX.Element {
  const { t } = useI18n();
  const id = `param-${parameter.name}`;
  const shared = {
    id,
    value,
    onChange: (event: React.ChangeEvent<HTMLInputElement>) => onChange(event.target.value),
    placeholder: parameter.required
      ? t("reporting.viewer.required")
      : t("reporting.viewer.optional"),
    "aria-required": parameter.required,
  };
  if (parameter.type === "boolean") {
    return (
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="checkbox"
          checked={value === "true"}
          onChange={(event) => onChange(event.target.checked ? "true" : "false")}
          aria-required={parameter.required}
        />
        <Label htmlFor={id}>{parameter.name}</Label>
      </div>
    );
  }
  if (parameter.type === "int" || parameter.type === "decimal") {
    return (
      <div className="space-y-1">
        <Label htmlFor={id}>{parameter.name}</Label>
        <Input {...shared} inputMode="decimal" />
      </div>
    );
  }
  if (parameter.type === "date") {
    return (
      <div className="space-y-1">
        <Label htmlFor={id}>{parameter.name}</Label>
        <Input {...shared} type="date" />
      </div>
    );
  }
  if (parameter.type === "datetime") {
    return (
      // Its value names the moment, whatever the zone of the server.
      <DateTimeWidget
        def={{
          name: parameter.name,
          type: "datetime",
          label: parameter.name,
          required: parameter.required,
        }}
        value={value}
        onChange={(moment) => onChange(typeof moment === "string" ? moment : "")}
      />
    );
  }
  return (
    <div className="space-y-1">
      <Label htmlFor={id}>{parameter.name}</Label>
      <Input {...shared} type="text" />
    </div>
  );
}

export function ReportViewerPage(): JSX.Element {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const params = useParams();
  const reportId = params.id;
  const key = params.key;
  const [savedTitle, setSavedTitle] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<{ title: string; parameters: QueryParameter[] } | null>(
    null,
  );
  useEffect(() => {
    if (reportId === undefined) return;
    let cancelled = false;
    apiFetch(`/api/v1/resource/reporting.Report/${encodeURIComponent(reportId)}`)
      .then(async (response) => {
        if (!response.ok || cancelled) return;
        const body = (await response.json()) as { title?: unknown };
        if (typeof body.title === "string") setSavedTitle(body.title);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [reportId]);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [payload, setPayload] = useState<ReportPayload | null>(null);
  const [view, setView] = useState<"table" | ReportChartKind>("table");
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [fileNote, setFileNote] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (key === undefined) return;
    let cancelled = false;
    fetchQueryReports()
      .then((reports) => {
        if (!cancelled) {
          const found = reports.find((item) => item.key === key) ?? null;
          setCatalog(found === null ? null : { title: found.title, parameters: found.parameters });
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [key]);

  const run = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setRunning(true);
    setError(null);
    try {
      const parsed: Record<string, unknown> = {};
      for (const parameter of catalog?.parameters ?? []) {
        parsed[parameter.name] = coerceParam(parameter, paramValues[parameter.name] ?? "", t);
      }
      const result =
        reportId !== undefined
          ? await runSavedReport(reportId, parsed, controller.signal)
          : key !== undefined
            ? await runQueryReport(key, parsed, controller.signal)
            : null;
      if (!controller.signal.aborted) setPayload(result);
    } catch (err) {
      if (!controller.signal.aborted) {
        setPayload(null);
        setError(err instanceof Error ? err.message : t("reporting.viewer.run_failed"));
      }
    } finally {
      if (!controller.signal.aborted) setRunning(false);
    }
  }, [reportId, key, paramValues, catalog, t]);

  // Initial load only: later runs fire from the form submit.
  const initialKey = `${reportId ?? ""}:${key ?? ""}`;
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    void run();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- re-run only when the report key changes, not when `run` is recreated
  }, [initialKey]);

  useEffect(() => () => abortRef.current?.abort(), []);

  async function exportFile(format: "csv" | "xlsx"): Promise<void> {
    setExporting(true);
    setError(null);
    setFileNote(null);
    try {
      const parsed: Record<string, unknown> = {};
      for (const parameter of catalog?.parameters ?? []) {
        parsed[parameter.name] = coerceParam(parameter, paramValues[parameter.name] ?? "", t);
      }
      const started = await startRun({
        kind: "export",
        format,
        report_id: reportId,
        query_name: key,
        params: parsed,
      });
      void queryClient.invalidateQueries({ queryKey: MY_FILES_KEY });
      for (let attempt = 0; attempt < 60; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const status = await fetchRunStatus(started.run_id);
        if (status.status === "done") {
          const { download_url } = await fetchRunDownload(started.run_id);
          saveLink(download_url);
          if ((status.found_rows ?? 0) > status.total_rows) {
            setFileNote(
              t("reporting.viewer.export_cut_off", {
                shown: status.total_rows,
                total: status.found_rows ?? 0,
              }),
            );
          }
          return;
        }
        if (status.status === "failed") {
          setError(status.error ?? t("reporting.viewer.export_failed"));
          return;
        }
        if (status.status === "expired") {
          setError(t("reporting.viewer.export_gone"));
          return;
        }
      }
      setError(t("reporting.viewer.export_timeout"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("reporting.viewer.export_failed"));
    } finally {
      setExporting(false);
    }
  }

  const title =
    catalog?.title ??
    savedTitle ??
    (reportId !== undefined ? t("reporting.viewer.title") : (key ?? t("reporting.viewer.title")));
  const hasGroups = (payload?.groups ?? []).length > 0;
  const chartKind: ReportChartKind | null = view === "table" || !hasGroups ? null : view;
  const singleFigure =
    payload !== null && !hasGroups && payload.rows.length === 1 && payload.columns.length === 1
      ? payload.rows[0]?.[payload.columns[0]?.name ?? ""]
      : null;

  return (
    <div aria-labelledby="viewer-title" className="space-y-4 p-6">
      <h1 id="viewer-title" className="text-2xl font-semibold">
        {title}
      </h1>
      <p role="status" aria-live="polite" className="sr-only">
        {running ? t("reporting.runs.running") : exporting ? t("reporting.viewer.exporting") : ""}
      </p>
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
            <ParamInput
              key={parameter.name}
              parameter={parameter}
              value={paramValues[parameter.name] ?? (parameter.type === "boolean" ? "false" : "")}
              onChange={(value) =>
                setParamValues((previous) => ({ ...previous, [parameter.name]: value }))
              }
            />
          ))}
          <div className="flex items-end">
            <Button type="submit" disabled={running}>
              {t("reporting.viewer.run")}
            </Button>
          </div>
        </form>
      )}
      <div
        className="flex flex-wrap gap-2"
        role="toolbar"
        aria-label={t("reporting.viewer.actions")}
      >
        <Button
          variant={view === "table" ? "default" : "outline"}
          aria-pressed={view === "table"}
          onClick={() => setView("table")}
        >
          <Table2 className="size-4" aria-hidden />
          {t("reporting.viewer.table")}
        </Button>
        <Button
          variant={view === "bar" ? "default" : "outline"}
          aria-pressed={view === "bar"}
          onClick={() => setView("bar")}
          disabled={!hasGroups}
        >
          <BarChart3 className="size-4" aria-hidden />
          {t("reporting.viewer.bar")}
        </Button>
        <Button
          variant={view === "line" ? "default" : "outline"}
          aria-pressed={view === "line"}
          onClick={() => setView("line")}
          disabled={!hasGroups}
        >
          <LineChart className="size-4" aria-hidden />
          {t("reporting.viewer.line")}
        </Button>
        <Button
          variant={view === "pie" ? "default" : "outline"}
          aria-pressed={view === "pie"}
          onClick={() => setView("pie")}
          disabled={!hasGroups}
        >
          <PieChart className="size-4" aria-hidden />
          {t("reporting.viewer.pie")}
        </Button>
        {payload?.can_export === true && (
          <>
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
          </>
        )}
      </div>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {fileNote !== null && <p role="status">{fileNote}</p>}
      {payload !== null && chartKind === null && (
        <ReportResultTable
          payload={payload}
          title={title}
          measureLabels={measureLabelsOf(payload)}
        />
      )}
      {payload !== null && chartKind !== null && (
        <ReportCharts payload={payload} kind={chartKind} title={title} />
      )}
      {typeof singleFigure === "number" ||
      (typeof singleFigure === "string" &&
        singleFigure.trim() !== "" &&
        !Number.isNaN(Number(singleFigure))) ? (
        <NumberCard title={title} figure={singleFigure} />
      ) : null}
    </div>
  );
}
