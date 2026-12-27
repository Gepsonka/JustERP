import { callModuleRoute, fetchModuleRoute, readModuleFile } from "@justerp/engine";

/**
 * Compliance API client (issue #71): tenant exports and anonymization.
 *
 * Every route is Tenant Admin only and lives under the module prefix
 * (`/api/v1/m/compliance`, stable alias `/api/v1/compliance`). Requests go
 * through the engine's helper, which sends the session's token and throws
 * `ApiError` for a refusal.
 */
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
  /** Who a subject export is about; in the answer of its run only. */
  record?: RecordName | null;
}

/** A record as a person knows it. */
export interface RecordName {
  id: string;
  name: string | null;
  title: string | null;
}

/** The record by number and title. */
export function recordName(record: RecordName): string {
  const names = [record.name, record.title].filter((item) => item !== null && item !== "");
  return names.length === 0 ? record.id : [...new Set(names)].join(" — ");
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

/** A record that stays as it was issued; `reason` is a message key. */
export interface KeptRecord {
  id: string;
  name: string;
  /** Last day, as an ISO date. */
  until: string;
  reason: string;
}

/** What a run keeps of one record type: how many records, and the first of them. */
export interface KeptRecords {
  kept?: KeptRecord[];
  kept_rows?: number;
}

export interface AnonymizationPreview {
  entities: Record<
    string,
    KeptRecords & {
      rows: number;
      fields: Record<string, number>;
      /** Records with a value of each deleted custom field. */
      deleted_fields?: Record<string, number>;
      personal_fields: string[];
      skipped: string[];
    }
  >;
  total_rows: number;
}

export interface AnonymizationRun {
  id: string;
  status: "preview" | "running" | "done" | "failed" | "cancelled";
  scope: Record<string, unknown>;
  /** The one record a preview names; `null` for a filtered set. */
  record?: RecordName | null;
  /** Modules that are switched off and keep their files; in a preview's answer only. */
  files_left?: string[];
  /** Switched-off modules whose records may hold the person's data; in a preview's answer only. */
  modules_off?: string[];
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

/** Fetch a download, branching on ``Content-Disposition`` (link vs file). */
async function downloadResult(path: string): Promise<ExportDownloadResult> {
  const response = await fetchModuleRoute(path);
  const disposition = response.headers.get("content-disposition") ?? "";
  if (disposition.toLowerCase().startsWith("attachment")) {
    const { blob, filename } = await readModuleFile(response);
    return { kind: "file", blob, filename };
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

export function createComplianceClient() {
  const base = "/api/v1/m/compliance";
  return {
    listExports: () => callModuleRoute<ExportJob[]>(`${base}/exports`),
    createExport: (body: {
      kind: "full" | "subject";
      entity?: string;
      document_id?: string;
      include_attachments?: boolean;
      one_time_use?: boolean;
      retention_days?: number;
    }) =>
      callModuleRoute<ExportJob>(`${base}/exports`, { method: "POST", body: JSON.stringify(body) }),
    runExport: (jobId: string) =>
      callModuleRoute<ExportJob>(`${base}/exports/${jobId}/run`, { method: "POST" }),
    downloadExport: (jobId: string) => downloadResult(`${base}/exports/${jobId}/download`),
    cancelExport: (jobId: string) =>
      callModuleRoute<ExportJob>(`${base}/exports/${jobId}/cancel`, { method: "POST" }),
    getExport: (jobId: string) => callModuleRoute<ExportJob>(`${base}/exports/${jobId}`),
    deleteExport: (jobId: string) =>
      callModuleRoute<ExportJob>(`${base}/exports/${jobId}`, { method: "DELETE" }),
    previewAnonymization: (scope: AnonymizationScope) =>
      callModuleRoute<AnonymizationRun>(`${base}/anonymizations/preview`, {
        method: "POST",
        body: JSON.stringify(scope),
      }),
    /** `scope` is what the person confirmed; the server refuses any other. */
    executeAnonymization: (runId: string, confirmation: string, scope: AnonymizationScope) =>
      callModuleRoute<AnonymizationRun>(`${base}/anonymizations/execute`, {
        method: "POST",
        body: JSON.stringify({ run_id: runId, confirmation, scope }),
      }),
    listRuns: () => callModuleRoute<AnonymizationRun[]>(`${base}/anonymizations`),
    getRun: (runId: string) => callModuleRoute<AnonymizationRun>(`${base}/anonymizations/${runId}`),
    cancelRun: (runId: string) =>
      callModuleRoute<AnonymizationRun>(`${base}/anonymizations/${runId}/cancel`, {
        method: "POST",
      }),
    listLog: () => callModuleRoute<AnonymizationLogEntry[]>(`${base}/anonymizations/log/entries`),
  };
}

export type ComplianceClient = ReturnType<typeof createComplianceClient>;
