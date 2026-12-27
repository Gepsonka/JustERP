/**
 * Reporting API client (issue #53): typed fetch wrappers for the
 * `/api/v1/reporting` stable prefix. Auth rides the session token like
 * every other module client; errors surface as `ReportingApiError` with
 * the HTTP status so pages can render 403/404 states.
 */
import { problemMessage, sendModuleRequest } from "@justerp/engine";
import type { ChartDatum } from "@justerp/ui";
import { onlyCurrency, type CurrencyCode } from "./currencies.js";

/** Headers as a plain object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

export class ReportingApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ReportingApiError";
    this.status = status;
  }
  isForbidden(): boolean {
    return this.status === 403;
  }
  isNotFound(): boolean {
    return this.status === 404;
  }
}

/** The session's request, JSON even where there is no body to say so. */
export function apiFetch(path: string, init?: ApiRequestInit): Promise<Response> {
  return sendModuleRequest(path, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
  });
}

async function readJson<T>(response: Response, what: string): Promise<T> {
  if (!response.ok) {
    const problem = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    throw new ReportingApiError(
      response.status,
      problemMessage(problem, `${what}: HTTP ${response.status}`),
    );
  }
  return (await response.json()) as T;
}

export interface ReportColumn {
  name: string;
  label: string;
}

export interface ReportMeasure {
  measure: string;
  field?: string | null;
  /** Amounts only: in the currency of their line, in the company's, or in one nobody knows. */
  currency?: "field" | "company" | "unknown";
}

export interface ReportPayload {
  entity?: string;
  report?: string;
  columns: ReportColumn[];
  rows: Record<string, unknown>[];
  groups?: ReportGroup[];
  group_by?: string | null;
  /** The period of a report by date. */
  bucket?: string | null;
  measures?: ReportMeasure[];
  /** Of a report with a line per group and currency: all it has, the most used first. */
  currencies?: { currency: CurrencyCode; records: number }[];
  truncated?: boolean;
  total?: number;
  /** All records the report found, the ones cut off included. */
  total_rows?: number;
  /** Whether the caller may have it as a file (the server decides again on ordering one). */
  can_export?: boolean;
}

export interface ReportGroup {
  key: string | null;
  label: string;
  value: number | string | null;
  values?: (number | string | null)[];
  currency?: CurrencyCode;
  /** The line "Other", which adds up `records` records of all groups without a line. */
  other?: boolean;
  records?: number;
}

export interface QueryParameter {
  name: string;
  type: string;
  required: boolean;
  default: unknown;
}

export interface QueryReport {
  key: string;
  title: string;
  module: string;
  entity: string;
  scope: string;
  reads: string[];
  description: string;
  parameters: QueryParameter[];
  columns: string[];
  allowed_roles: string[];
}

export interface SavedReport {
  id: string;
  title: string;
  kind: "builder" | "query";
  entity_key: string;
  query_name: string | null;
  definition: Record<string, unknown>;
}

export interface ReportRunStatus {
  run_id: string;
  status: "pending" | "running" | "done" | "failed" | "expired";
  kind: string;
  format: string;
  total_rows: number;
  /** More than `total_rows` when the file was cut off. */
  found_rows?: number | null;
  result_size: number | null;
  error: string | null;
}

export interface DashboardWidget {
  id: string;
  title: string;
  kind: "number" | "bar" | "line" | "pie";
  report_id?: string | null;
  query_name?: string | null;
  entity_key?: string;
  definition?: Record<string, unknown> | null;
  params?: Record<string, unknown>;
}

export async function fetchQueryReports(signal?: AbortSignal): Promise<QueryReport[]> {
  const response = await apiFetch("/api/v1/reporting/reports/query", { signal });
  const body = await readJson<{ reports?: QueryReport[] }>(response, "query reports");
  return Array.isArray(body.reports) ? body.reports : [];
}

export async function runBuilder(
  entity: string,
  definition: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<ReportPayload> {
  const response = await apiFetch("/api/v1/reporting/run/builder", {
    method: "POST",
    body: JSON.stringify({ entity, definition }),
    signal,
  });
  return readJson<ReportPayload>(response, "builder run");
}

export async function runQueryReport(
  key: string,
  params: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<ReportPayload> {
  const response = await apiFetch(`/api/v1/reporting/run/query/${encodeURIComponent(key)}`, {
    method: "POST",
    body: JSON.stringify({ params }),
    signal,
  });
  return readJson<ReportPayload>(response, "query run");
}

export async function runSavedReport(
  reportId: string,
  params: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<ReportPayload> {
  const response = await apiFetch(`/api/v1/reporting/run/report/${encodeURIComponent(reportId)}`, {
    method: "POST",
    body: JSON.stringify({ params }),
    signal,
  });
  return readJson<ReportPayload>(response, "saved report run");
}

export async function startRun(options: {
  kind: "run" | "export";
  format: "csv" | "xlsx" | "pdf";
  report_id?: string | null;
  query_name?: string | null;
  entity_key?: string;
  definition?: Record<string, unknown> | null;
  params?: Record<string, unknown>;
}): Promise<{ run_id: string; status: string }> {
  const response = await apiFetch("/api/v1/reporting/runs", {
    method: "POST",
    body: JSON.stringify(options),
  });
  return readJson(response, "report run");
}

export async function fetchRunStatus(runId: string): Promise<ReportRunStatus> {
  const response = await apiFetch(`/api/v1/reporting/runs/${encodeURIComponent(runId)}`);
  return readJson<ReportRunStatus>(response, "run status");
}

export async function fetchRunDownload(runId: string): Promise<{ download_url: string }> {
  const response = await apiFetch(`/api/v1/reporting/runs/${encodeURIComponent(runId)}/download`);
  return readJson(response, "run download");
}

/** The groups for a chart card. Amounts arrive as text; `text` keeps them exact in its table. */
export function toChartData(payload: ReportPayload): ChartDatum[] {
  return (payload.groups ?? []).map((group) => ({
    key: group.key,
    label: group.label,
    value: group.value === null ? null : Number(group.value),
    ...(typeof group.value === "string" ? { text: group.value } : {}),
    ...(group.other === true ? { other: true } : {}),
  }));
}

/** `[shown, all]` for a table that ends before the report does. */
export function cutOff(payload: ReportPayload): [number, number] | null {
  const all = payload.total_rows ?? 0;
  const shown = payload.rows.length;
  // The other records of a grouped report are in its line "Other".
  return payload.groups === undefined && all > shown ? [shown, all] : null;
}

/** First value of the first row/group: the number-card figure. */
export function toNumberFigure(payload: ReportPayload): number | string | null {
  if ((payload.groups ?? []).length > 0) {
    const first = payload.groups?.[0];
    if (first === undefined) return null;
    return typeof first.value === "number" || typeof first.value === "string" ? first.value : null;
  }
  const row = payload.rows[0];
  if (row === undefined) return null;
  const firstColumn = payload.columns[0]?.name;
  if (firstColumn === undefined) return null;
  const value = row[firstColumn];
  return typeof value === "number" || typeof value === "string" ? value : null;
}

/**
 * Human labels for grouped measure columns (`sum(total)` over bare `Value 1`),
 * with the currency when all amounts are in the same one.
 */
export function measureLabelsOf(payload: ReportPayload): string[] | undefined {
  if (!payload.measures || payload.measures.length === 0) return undefined;
  const currency = onlyCurrency(payload);
  return payload.measures.map((item) => {
    const label = item.field ? `${item.measure}(${item.field})` : item.measure;
    return item.currency === "field" && currency !== undefined ? `${label} (${currency})` : label;
  });
}
