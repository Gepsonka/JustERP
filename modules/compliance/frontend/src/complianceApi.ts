/**
 * Compliance API client (issue #71): tenant exports and anonymization.
 *
 * Every route is Tenant Admin only and lives under the module prefix
 * (`/api/v1/m/compliance`, stable alias `/api/v1/compliance`). Like the
 * other module clients the fetch implementation is injectable, so tests
 * prove the exact request shapes without a server.
 */
export class ComplianceApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ComplianceApiError";
    this.status = status;
  }
}

export interface ExportJob {
  id: string;
  kind: "full" | "subject";
  status: "queued" | "running" | "done" | "failed" | "cancelled" | "expired";
  params: Record<string, unknown>;
  total_entities: number;
  done_entities: number;
  row_counts: Record<string, { rows: number; deleted?: number }>;
  manifest: Record<string, unknown>;
  result_name: string | null;
  file_size: number | null;
  file_sha256: string | null;
  download_count: number;
  max_downloads: number | null;
  error: string | null;
  expires_at: string;
  created_at: string;
}

/** A finished export download: a short-lived link, or the file itself.

Full exports mint a presigned S3 URL; subject exports ride on the job
row, so the API returns the JSON bytes directly as an attachment. The
branch keys off ``Content-Disposition`` (both bodies are JSON), never
on a guess from the job kind. */
export type ExportDownloadResult =
  | { kind: "link"; url: string; expires_in: number }
  | { kind: "file"; blob: Blob; filename: string };

export interface AnonymizationScope {
  kind: "document" | "entity" | "subject";
  entity: string;
  document_id?: string;
  filters?: string;
  include_attachments?: boolean;
}

export interface AnonymizationPreview {
  entities: Record<
    string,
    { rows: number; fields: Record<string, number>; personal_fields: string[]; skipped: string[] }
  >;
  total_rows: number;
}

export interface AnonymizationRun {
  id: string;
  status: "preview" | "running" | "done" | "failed" | "cancelled";
  scope: Record<string, unknown>;
  preview: AnonymizationPreview & Record<string, unknown>;
  preview_hash: string | null;
  confirmation: string | null;
  result: Record<string, unknown>;
  error: string | null;
  expires_at: string;
  created_at: string;
}

export interface AnonymizationLogEntry {
  id: string;
  run_id: string;
  requested_by: string;
  scope: Record<string, unknown>;
  entity_key: string;
  document_id: string | null;
  rows_affected: number;
  fields: string[];
  created_at: string;
}

type FetchImpl = (url: string, init?: RequestInit) => Promise<Response>;

async function readError(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown; title?: unknown };
    if (typeof body.detail === "string" && body.detail.length > 0) return body.detail;
    if (typeof body.title === "string" && body.title.length > 0) return body.title;
  } catch {
    /* fall through to the status text */
  }
  return `request failed with status ${response.status}`;
}

/** Fetch a download, branching on ``Content-Disposition`` (link vs file). */
async function downloadResult(fetchImpl: FetchImpl, path: string): Promise<ExportDownloadResult> {
  const response = await fetchImpl(path);
  if (!response.ok) throw new ComplianceApiError(response.status, await readError(response));
  const disposition = response.headers.get("content-disposition") ?? "";
  if (disposition.toLowerCase().startsWith("attachment")) {
    const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "export.json";
    return { kind: "file", blob: await response.blob(), filename };
  }
  const body = (await response.json()) as { url: string; expires_in: number };
  return { kind: "link", url: body.url, expires_in: body.expires_in };
}

let lastObjectUrl: string | null = null;

/** Save a download the way its kind demands: navigate to links, anchor blobs.

The previous blob URL (if any) is revoked when the next download starts:
no timers, no race with the click, no leak growth. */
export function saveDownload(result: ExportDownloadResult): void {
  if (lastObjectUrl !== null) {
    URL.revokeObjectURL(lastObjectUrl);
    lastObjectUrl = null;
  }
  const anchor = document.createElement("a");
  if (result.kind === "link") {
    anchor.href = result.url;
    anchor.rel = "noopener";
  } else {
    const objectUrl = URL.createObjectURL(result.blob);
    lastObjectUrl = objectUrl;
    anchor.href = objectUrl;
    anchor.download = result.filename;
  }
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

export function createComplianceClient(fetchImpl?: FetchImpl, token?: string) {
  const impl: FetchImpl = fetchImpl ?? ((url, init) => fetch(url, init));
  async function call<T>(path: string, init?: RequestInit): Promise<T> {
    const headers: Record<string, string> = {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    };
    const response = await impl(path, { ...init, headers });
    if (!response.ok) throw new ComplianceApiError(response.status, await readError(response));
    return (await response.json()) as T;
  }
  const base = "/api/v1/m/compliance";
  return {
    listExports: () => call<ExportJob[]>(`${base}/exports`),
    createExport: (body: {
      kind: "full" | "subject";
      entity?: string;
      document_id?: string;
      include_attachments?: boolean;
      one_time_use?: boolean;
      retention_days?: number;
    }) => call<ExportJob>(`${base}/exports`, { method: "POST", body: JSON.stringify(body) }),
    runExport: (jobId: string) =>
      call<ExportJob>(`${base}/exports/${jobId}/run`, { method: "POST" }),
    downloadExport: (jobId: string) => downloadResult(impl, `${base}/exports/${jobId}/download`),
    cancelExport: (jobId: string) =>
      call<ExportJob>(`${base}/exports/${jobId}/cancel`, { method: "POST" }),
    getExport: (jobId: string) => call<ExportJob>(`${base}/exports/${jobId}`),
    deleteExport: (jobId: string) =>
      call<ExportJob>(`${base}/exports/${jobId}`, { method: "DELETE" }),
    previewAnonymization: (scope: AnonymizationScope) =>
      call<AnonymizationRun>(`${base}/anonymizations/preview`, {
        method: "POST",
        body: JSON.stringify(scope),
      }),
    executeAnonymization: (runId: string, confirmation: string) =>
      call<AnonymizationRun>(`${base}/anonymizations/execute`, {
        method: "POST",
        body: JSON.stringify({ run_id: runId, confirmation }),
      }),
    listRuns: () => call<AnonymizationRun[]>(`${base}/anonymizations`),
    getRun: (runId: string) => call<AnonymizationRun>(`${base}/anonymizations/${runId}`),
    cancelRun: (runId: string) =>
      call<AnonymizationRun>(`${base}/anonymizations/${runId}/cancel`, { method: "POST" }),
    listLog: () => call<AnonymizationLogEntry[]>(`${base}/anonymizations/log/entries`),
  };
}

export type ComplianceClient = ReturnType<typeof createComplianceClient>;
