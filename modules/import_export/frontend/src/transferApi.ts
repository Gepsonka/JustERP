/**
 * Typed client for the import/export module API (issues #52, #223).
 *
 * Shapes mirror `erp_import_export` (served at the stable `api_prefix`
 * `/api/v1/import_export/...`): preview upload, confirmed run, job
 * status, error-report and export downloads. Requests go through the
 * engine's module request helper, and failures surface as engine `ApiError`,
 * so the dialogs share the kernel's error renderer (403 reads as a permission
 * message, 400 carries the field errors).
 */
import {
  ApiError,
  readModuleFile,
  sendModuleRequest,
  type ConflictDetails,
  type ModuleFile,
} from "@justerp/engine";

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

/** What stands before the decimals. */
export type DecimalSign = "," | ".";
/** Which part of a date comes first, second and third. */
export type DateOrder = "ymd" | "dmy" | "mdy";

/** A way of writing: `value` is null when the person has to choose. */
export interface WritingSetting<Way extends string> {
  value: Way | null;
  source: "chosen" | "file" | "language" | "undecided";
  /** Whether anything in the file depends on it. */
  matters: boolean;
  /** Why the chosen way can't be right, if the file disproves it; the import is refused. */
  problem: string | null;
}

/** How the file writes numbers and dates, with a few of its values. */
export interface FileReading {
  decimal_sign: WritingSetting<DecimalSign>;
  date_order: WritingSetting<DateOrder>;
  /** Sentences about values that no single way fits; the import is refused. */
  contradictions: string[];
  /** A question about two cells that may be one number, which no rule can answer. */
  hint: string | null;
  /** Whose clock the times are on; null when no column has times. */
  time_zone: string | null;
  columns: {
    column: string;
    field: string;
    /**
     * `read` is in the person's own format, or null when the value can't be read. `note`
     * says that the clocks leave out this time or have it twice.
     */
    values: { row: number; written: string; read: string | null; note?: string }[];
  }[];
}

/** The part of a preview that depends on the mapping and on the way of writing. */
export interface MappedPreview {
  reading: FileReading;
  rows: ImportPreviewRow[];
  validation: { valid: number; invalid: number };
}

/** `POST .../import/{entity}` response: preview, no writes. */
export interface ImportPreview extends MappedPreview {
  job: TransferJob;
  columns: string[];
  suggested_mapping: Record<string, string | null>;
  fields: ImportPreviewField[];
}

/** What the person chose; null leaves it to the server's suggestion. */
export interface ChosenWriting {
  decimalSign: DecimalSign | null;
  dateOrder: DateOrder | null;
}

/** Options for `POST .../import/{entity}/{job}/run`. */
export interface RunImportOptions extends ChosenWriting {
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
  /** Whether the caller can fetch the finished file; the server checks their rights. */
  available?: boolean;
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

export type DownloadedFile = ModuleFile;

/** Import/export job cache keys (`/api/v1/import_export/...`, issue #223). */
export const transferKeys = {
  all: ["transfer"] as const,
  job: (kind: "import" | "export", entity: string, jobId: string) =>
    [...transferKeys.all, kind, entity, jobId] as const,
};

/** Headers as a plain object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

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
  const response = await sendModuleRequest(`${BASE}${path}`, init);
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
  if (response.status === 409) {
    const body = await parseBody(response);
    const { details } = (body ?? {}) as { details?: ConflictDetails };
    throw new ApiError(409, errorMessage(body, "Request failed: 409"), { details });
  }
  if (!response.ok) throw new ApiError(response.status, `Request failed: ${response.status}`);
  return (await parseBody(response)) as T;
}

async function download(path: string, init?: ApiRequestInit): Promise<DownloadedFile> {
  const response = await sendModuleRequest(`${BASE}${path}`, init);
  if (!response.ok) {
    let message = `Request failed: ${response.status}`;
    try {
      message = errorMessage(await response.json(), message);
    } catch {
      message = response.status === 403 ? "Not allowed" : message;
    }
    throw new ApiError(response.status, message);
  }
  return readModuleFile(response);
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
 * Read the stored upload again, with another mapping or way of writing (no
 * writes). A way that is null is suggested, as in the first preview.
 */
export function previewImportAgain(
  entity: string,
  jobId: string,
  columnMapping: Record<string, string | null>,
  writing: ChosenWriting,
  options?: { signal?: AbortSignal },
): Promise<MappedPreview> {
  return request<MappedPreview>(`/import/${entity}/${jobId}/preview`, {
    method: "POST",
    signal: options?.signal,
    body: JSON.stringify({
      column_mapping: columnMapping,
      decimal_sign: writing.decimalSign,
      date_order: writing.dateOrder,
    }),
  });
}

/**
 * Run a confirmed import through the single write path. `column_mapping`
 * maps file columns to writable field names (`null` skips the column).
 * Without a way of writing the server only takes `1234.56` and ISO dates.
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
      decimal_sign: options.decimalSign,
      date_order: options.dateOrder,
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
