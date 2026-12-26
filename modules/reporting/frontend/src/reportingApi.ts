/**
 * Reporting API client (issue #53): typed fetch wrappers for the
 * `/api/v1/reporting` stable prefix. Auth rides the session token like
 * every other module client; errors surface as `ReportingApiError` with
 * the HTTP status so pages can render 403/404 states.
 */
import { useSessionStore } from "@justerp/engine";

/** Plain-object headers only: they are spread into the merged header object. */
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

export async function apiFetch(path: string, init?: ApiRequestInit): Promise<Response> {
  const token = useSessionStore.getState().accessToken;
  return fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers ?? {}),

      ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
    },
  });
}

async function readJson<T>(response: Response, what: string): Promise<T> {
  if (!response.ok) {
    const detail = await response.text().catch(() => "");
    throw new ReportingApiError(
      response.status,
      `${what}: HTTP ${response.status}${detail !== "" ? ` — ${detail.slice(0, 200)}` : ""}`,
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
}

export interface ReportPayload {
  entity?: string;
  report?: string;
  columns: ReportColumn[];
  rows: Record<string, unknown>[];
  groups?: ReportGroup[];
  group_by?: string | null;
  measures?: ReportMeasure[];
  truncated?: boolean;
  total?: number;
  total_rows?: number;
  /** Whether the caller may have it as a file (the server decides again on ordering one). */
  can_export?: boolean;
}

export interface ReportGroup {
  key: string | null;
  label: string;
  value: number | string | null;
  values?: (number | string | null)[];
  other?: boolean;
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

/** Groups plus the report's own total, for chart cards and number cards. */
export function toChartData(
  payload: ReportPayload,
): { key: string | null; label: string; value: number }[] {
  return (payload.groups ?? []).map((group) => ({
    key: group.key,
    label: group.label,
    value: typeof group.value === "number" ? group.value : Number(group.value ?? 0),
  }));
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

/** Human labels for grouped measure columns (`sum(total)` over bare `Value 1`). */
export function measureLabelsOf(payload: ReportPayload): string[] | undefined {
  if (!payload.measures || payload.measures.length === 0) return undefined;
  return payload.measures.map((item) =>
    item.field ? `${item.measure}(${item.field})` : item.measure,
  );
}
