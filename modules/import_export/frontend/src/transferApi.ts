/**
 * Typed client for the import/export module API (issues #52, #223).
 *
 * Shapes mirror `erp_import_export` (served at the stable `api_prefix`
 * `/api/v1/import_export/...`): preview upload, confirmed run, job
 * status, error-report and export downloads. The shell owns auth — the
 * bearer token comes from the session store exactly like the webhooks
 * module client — and failures surface as engine `ApiError`, so the
 * dialogs share the kernel's error renderer (403 reads as a permission
 * message, 400 carries the field errors).
 */
import { ApiError, useSessionStore } from "@justerp/engine";

/** Stable module mount (manifest `api_prefix`, issue #223). */
const BASE = "/api/v1/import_export";

/** One writable field the preview suggests mappings against. */
export interface ImportPreviewField {
  name: string;
  label: string;
  type: string;
  required: boolean;
}

/** One dry-run row: coerced values plus that row's validation problems. */
export interface ImportPreviewRow {
  row: number;
  values: Record<string, unknown>;
  errors: { field: string; message: string }[];
}

/** `POST .../import/{entity}` response: preview, no writes. */
export interface ImportPreview {
  job: TransferJob;
  columns: string[];
  suggested_mapping: Record<string, string | null>;
  fields: ImportPreviewField[];
  rows: ImportPreviewRow[];
  validation: { valid: number; invalid: number };
}

/** Options for `POST .../import/{entity}/{job}/run`. */
export interface RunImportOptions {
  columnMapping: Record<string, string | null>;
  mode?: "create" | "update";
  keyField?: string;
  onMissing?: "create" | "error";
  onError?: "collect" | "fail";
  atomic?: boolean;
}

/** `POST .../run` response: per-row summary, never the row data. */
export interface RunImportResult {
  job_id: string;
  status: string;
  summary: {
    created: number;
    updated: number;
    failed: number;
    total: number;
    truncated_report: boolean;
  };
  has_error_report: boolean;
}

/** One row of `import_export.transfer_job`: progress plus the summary. */
export interface TransferJob {
  id: string;
  tenant_id: string;
  kind: "import" | "export";
  entity_key: string;
  status: "preview" | "pending" | "running" | "done" | "failed" | "expired";
  requested_by: string;
  file_name: string | null;
  content_type: string | null;
  total_rows: number;
  done_rows: number;
  failed_rows: number;
  expires_at: string;
  summary: Record<string, unknown> | null;
  has_result: boolean;
}

/** Options for `POST .../export/{entity}`. */
export interface StartExportOptions {
  columns?: string[] | null;
  filters?: Record<string, unknown> | string | null;
  orderBy?: string | null;
  format?: "csv" | "xlsx";
  limit?: number;
}

/** `POST .../export/{entity}` response: the finished-file job. */
export interface StartExportResult {
  job_id: string;
  status: string;
  summary: { rows: number; format: string; truncated: boolean };
}

/** A downloaded result file: payload plus the server's filename. */
export interface DownloadedFile {
  blob: Blob;
  filename: string;
  contentType: string;
}

/** Import/export job cache keys (`/api/v1/import_export/...`, issue #223). */
export const transferKeys = {
  all: ["transfer"] as const,
  job: (kind: "import" | "export", entity: string, jobId: string) =>
    [...transferKeys.all, kind, entity, jobId] as const,
};

/** Plain-object headers only: they are spread into the merged header object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = useSessionStore.getState().accessToken;
  return {
    ...(extra ?? {}),

    ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
  };
}

function errorMessage(body: unknown, fallback: string): string {
  if (typeof body === "object" && body !== null) {
    const record = body as Record<string, unknown>;
    if (typeof record.message === "string" && record.message.length > 0) {
      return record.message;
    }
    if (typeof record.detail === "string" && record.detail.length > 0) {
      return record.detail;
    }
  }
  return fallback;
}

async function parseBody(response: Response): Promise<unknown> {
  try {
    return (await response.json()) as unknown;
  } catch {
    return null;
  }
}

function fieldErrorsFrom(body: unknown): { field: string; message: string }[] {
  if (typeof body !== "object" || body === null) return [];
  const record = body as Record<string, unknown>;
  const raw = record.field_errors ?? record.fieldErrors;
  if (!Array.isArray(raw)) return [];
  return raw
    .filter(
      (item: unknown): item is Record<string, unknown> =>
        typeof item === "object" &&
        item !== null &&
        typeof (item as Record<string, unknown>).message === "string",
    )
    .map((item) => ({
      field: typeof item.field === "string" ? item.field : "",
      message: item.message as string,
    }));
}

async function request<T>(path: string, init?: ApiRequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers: authHeaders(init?.headers),
  });
  if (response.status === 404) throw new ApiError(404, "Not found (may be another tenant's job)");
  if (response.status === 403) {
    throw new ApiError(403, errorMessage(await parseBody(response), "Request failed: 403"));
  }
  if (response.status === 400) {
    const body = await parseBody(response);
    const fieldErrors = fieldErrorsFrom(body);
    throw new ApiError(
      400,
      fieldErrors.length > 0
        ? fieldErrors.map((item) => `${item.field}: ${item.message}`).join("; ")
        : errorMessage(body, "Request failed: 400"),
      { fieldErrors },
    );
  }
  if (!response.ok) throw new ApiError(response.status, `Request failed: ${response.status}`);
  return (await parseBody(response)) as T;
}

async function download(path: string, init?: ApiRequestInit): Promise<DownloadedFile> {
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers: authHeaders(init?.headers),
  });
  if (!response.ok) {
    let message = `Request failed: ${response.status}`;
    try {
      message = errorMessage(await response.json(), message);
    } catch {
      message = response.status === 403 ? "Not allowed" : message;
    }
    throw new ApiError(response.status, message);
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  return {
    blob: await response.blob(),
    filename: match?.[1] ?? "download",
    contentType: response.headers.get("content-type") ?? "application/octet-stream",
  };
}

/**
 * Store one CSV/XLSX upload and return its validation preview: detected
 * columns, the suggested column mapping, sample rows and dry-run
 * validation (no writes). Needs the entity's create right (issue #52).
 */
export function previewImport(entity: string, file: File): Promise<ImportPreview> {
  const form = new FormData();
  form.append("file", file, file.name);
  return request<ImportPreview>(`/import/${entity}`, { method: "POST", body: form });
}

/**
 * Run a confirmed import through the single write path. `column_mapping`
 * maps file columns to writable field names (`null` skips the column).
 */
export function runImport(
  entity: string,
  jobId: string,
  options: RunImportOptions,
): Promise<RunImportResult> {
  return request<RunImportResult>(`/import/${entity}/${jobId}/run`, {
    method: "POST",
    body: JSON.stringify({
      column_mapping: options.columnMapping,
      mode: options.mode ?? "create",
      key_field: options.keyField ?? null,
      on_missing: options.onMissing ?? "error",
      on_error: options.onError ?? "collect",
      atomic: options.atomic ?? false,
    }),
  });
}

/** Poll one import job (progress rows while running, summary when done). */
export function importJob(
  entity: string,
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<TransferJob> {
  return request<TransferJob>(`/import/${entity}/${jobId}`, { signal: options?.signal });
}

/** The failed-rows CSV of a finished import (requester or Tenant Admin). */
export function downloadImportErrors(entity: string, jobId: string): Promise<DownloadedFile> {
  return download(`/import/${entity}/${jobId}/errors`);
}

/**
 * Export the list's current view as a finished-file job (issue #52).
 * `columns` defaults to the list columns; `filters`/`order_by` carry the
 * list's current state. Reads respect the list's permission checks.
 */
export function startExport(
  entity: string,
  options?: StartExportOptions,
): Promise<StartExportResult> {
  return request<StartExportResult>(`/export/${entity}`, {
    method: "POST",
    body: JSON.stringify({
      columns: options?.columns ?? null,
      filters: options?.filters ?? null,
      order_by: options?.orderBy ?? null,
      format: options?.format ?? "csv",
      limit: options?.limit ?? 5000,
    }),
  });
}

/** Poll one export job (done carries the row count and truncation flag). */
export function exportJob(
  entity: string,
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<TransferJob> {
  return request<TransferJob>(`/export/${entity}/${jobId}`, { signal: options?.signal });
}

/** Download a finished export (the requester or a Tenant Admin only). */
export function downloadExport(entity: string, jobId: string): Promise<DownloadedFile> {
  return download(`/export/${entity}/${jobId}/download`);
}
