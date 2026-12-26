/**
 * Typed client for the printing module API (`/api/v1/m/printing/...`).
 *
 * The requests go through the app's own client, so the session's token, its
 * renewal and signing out work as on the app's pages. A refusal throws
 * `ApiError` with the status and the server's own words.
 */
import { callModuleRoute } from "@justerp/engine";

export interface PrintFormat {
  id: string;
  name: string;
  entity: string;
  title: string;
  template: string;
  header_html: string;
  footer_html: string;
  header_first_page_html: string;
  footer_first_page_html: string;
  paper_size: string;
  orientation: string;
  margin_top_mm: number;
  margin_bottom_mm: number;
  margin_left_mm: number;
  margin_right_mm: number;
  custom_width_mm: number | null;
  custom_height_mm: number | null;
  show_page_numbers: boolean;
  show_watermark: boolean;
  is_default: boolean;
  disabled: boolean;
  is_system: boolean;
  template_version: number;
}

export interface PrintFormatPatch {
  title?: string;
  template?: string;
  header_html?: string;
  footer_html?: string;
  header_first_page_html?: string;
  footer_first_page_html?: string;
  paper_size?: string;
  orientation?: string;
  margin_top_mm?: number;
  margin_bottom_mm?: number;
  margin_left_mm?: number;
  margin_right_mm?: number;
  custom_width_mm?: number | null;
  custom_height_mm?: number | null;
  show_page_numbers?: boolean;
  show_watermark?: boolean;
  is_default?: boolean;
  disabled?: boolean;
}

/** Everything a version holds; restoring it brings all of this back. */
export interface FormatVersion {
  version: number;
  title: string;
  template: string;
  header_html: string;
  footer_html: string;
  header_first_page_html: string;
  footer_first_page_html: string;
  paper_size: string;
  orientation: string;
  margin_top_mm: number;
  margin_bottom_mm: number;
  margin_left_mm: number;
  margin_right_mm: number;
  custom_width_mm: number | null;
  custom_height_mm: number | null;
  show_page_numbers: boolean;
  show_watermark: boolean;
  created_at: string | null;
}

export interface PrintLog {
  id: string;
  entity: string;
  document_id: string | null;
  format_id: string | null;
  format_version: number;
  output_kind: string;
  requested_by: string | null;
  created_at: string | null;
}

/** One PDF with every document, or a ZIP with one PDF each. */
export type BatchMode = "combined" | "zip";

export interface PrintBatch {
  batch_id: string;
  status: "queued" | "rendering" | "done" | "failed";
  entity: string;
  mode: string;
  total: number;
  done: number;
  error: FailureReason | null;
  download_url: string | null;
  result_size: number | null;
  result_mime: string | null;
}

export interface FormatField {
  name: string;
  label: string;
  type: string;
}

/** One format a person can print with. */
export interface FormatChoice {
  id: string;
  title: string;
  is_default: boolean;
}

export interface PreviewResult {
  html: string;
  content_security_policy: string;
}

/** Why a print failed; each has a text, `printing.jobs.error.<reason>`. */
export const FAILURE_REASONS = [
  "template_error",
  "too_heavy",
  "unavailable",
  "no_file",
  "expired",
] as const;
export type FailureReason = (typeof FAILURE_REASONS)[number];

export interface PrintJob {
  job_id: string;
  status: "queued" | "rendering" | "done" | "failed";
  entity: string;
  document_id: string;
  format_id: string;
  format_version: number;
  document_version: number;
  error: FailureReason | null;
  download_url: string | null;
  pdf_size: number | null;
}

const BASE = "/api/v1/m/printing";

/** The part of a request that sends `body`. */
function post(body: unknown, method = "POST"): RequestInit {
  return { method, body: JSON.stringify(body) };
}

function formatPath(id: string, action = ""): string {
  return `${BASE}/formats/${encodeURIComponent(id)}${action}`;
}

/** `path` with the parameters that have a value. */
function withQuery(path: string, values: Record<string, string | undefined>): string {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") query.set(name, value);
  }
  const suffix = query.toString();
  return suffix === "" ? path : `${path}?${suffix}`;
}

// eslint-disable-next-line @typescript-eslint/explicit-module-boundary-types -- PrintingClient below is this type
export function createPrintingClient() {
  return {
    listFormats: (entity?: string, includeDisabled = true) =>
      callModuleRoute<PrintFormat[]>(
        withQuery(`${BASE}/formats`, {
          entity,
          include_disabled: includeDisabled ? "true" : undefined,
        }),
      ),
    /** What the person can print with, the default first; empty without the print right. */
    formatChoices: (entity: string, documentId?: string, signal?: AbortSignal) =>
      callModuleRoute<FormatChoice[]>(
        withQuery(`${BASE}/formats/choices`, { entity, document_id: documentId }),
        { ...(signal === undefined ? {} : { signal }) },
      ),
    getFormat: (id: string) => callModuleRoute<PrintFormat>(formatPath(id)),
    updateFormat: (id: string, patch: PrintFormatPatch) =>
      callModuleRoute<PrintFormat>(formatPath(id), post(patch, "PATCH")),
    previewFormat: (
      id: string,
      input: { entity: string; document_id?: string; sample?: boolean },
      signal?: AbortSignal,
    ) =>
      callModuleRoute<PreviewResult>(formatPath(id, "/preview"), {
        ...post(input),
        ...(signal === undefined ? {} : { signal }),
      }),
    renderDocument: (id: string, entity: string, documentId: string) =>
      callModuleRoute<PrintJob>(
        formatPath(id, "/render"),
        post({ entity, document_id: documentId }),
      ),
    getJob: (jobId: string) =>
      callModuleRoute<PrintJob>(`${BASE}/jobs/${encodeURIComponent(jobId)}`),
    formatFields: (entity: string) =>
      callModuleRoute<FormatField[]>(withQuery(`${BASE}/formats/fields`, { entity })),
    listVersions: (id: string) => callModuleRoute<FormatVersion[]>(formatPath(id, "/versions")),
    restoreVersion: (id: string, version: number) =>
      callModuleRoute<PrintFormat>(formatPath(id, "/restore"), post({ version })),
    formatHtml: (id: string, input: { entity: string; document_id: string }) =>
      callModuleRoute<PreviewResult>(formatPath(id, "/html"), post(input)),
    listLogs: (entity?: string) =>
      callModuleRoute<PrintLog[]>(withQuery(`${BASE}/logs`, { entity })),
    renderList: (input: {
      entity: string;
      filters?: string;
      order_by?: string;
      columns?: string[];
      limit?: number;
      title?: string;
    }) => callModuleRoute<PrintBatch>(`${BASE}/lists/render`, post(input)),
    renderBatch: (input: {
      entity: string;
      document_ids: string[];
      mode?: BatchMode;
      format_id?: string;
    }) =>
      callModuleRoute<PrintBatch>(`${BASE}/batches/render`, post({ mode: "combined", ...input })),
    getBatch: (batchId: string) =>
      callModuleRoute<PrintBatch>(`${BASE}/batches/${encodeURIComponent(batchId)}`),
  };
}

export type PrintingClient = ReturnType<typeof createPrintingClient>;
