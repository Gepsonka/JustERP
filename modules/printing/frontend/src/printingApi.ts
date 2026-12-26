/**
 * Typed client for the printing module API (`/api/v1/m/printing/...`).
 *
 * Requests carry the signed-in person's session token; an embed can pass
 * another token.
 * Errors surface as {@link PrintingApiError} with the HTTP status, so
 * the editor can tell 403 (not an admin) from 404 and 409 apart.
 */
import { useSessionStore } from "@justerp/engine";

/** Plain-object headers only: they are spread into the merged header object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };
export class PrintingApiError extends Error {
  readonly status: number;
  /** What the API calls this refusal, when the screen has its own words for it. */
  readonly reason: string | null;

  constructor(status: number, message: string, reason: string | null = null) {
    super(message);
    this.name = "PrintingApiError";
    this.status = status;
    this.reason = reason;
  }
}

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

export interface PreviewResult {
  html: string;
  content_security_policy: string;
}

/** Why a print failed; each has a text, `printing.jobs.error.<reason>`. */
export const FAILURE_REASONS = [
  "template_error",
  "too_heavy",
  "out_of_memory",
  "crashed",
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

async function request(
  fetchImpl: typeof fetch,
  givenToken: string | null,
  path: string,
  init?: ApiRequestInit,
): Promise<unknown> {
  const token = givenToken ?? useSessionStore.getState().accessToken;
  const response = await fetchImpl(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers ?? {}),
      ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
    },
  });
  if (response.status === 204) return null;
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    // `detail` says what is wrong here; `title` only names the kind of error.
    const { detail, title, details } = (body ?? {}) as {
      detail?: unknown;
      title?: unknown;
      details?: { reason?: unknown } | null;
    };
    const message = [detail, title].find((text) => typeof text === "string" && text !== "");
    throw new PrintingApiError(
      response.status,
      typeof message === "string" ? message : `printing API: HTTP ${response.status}`,
      typeof details?.reason === "string" ? details.reason : null,
    );
  }
  return body;
}

export function createPrintingClient(fetchImpl: typeof fetch = fetch, token: string | null = null) {
  return {
    async listFormats(entity?: string, includeDisabled = true): Promise<PrintFormat[]> {
      const query = new URLSearchParams();
      if (entity) query.set("entity", entity);
      if (includeDisabled) query.set("include_disabled", "true");
      const suffix = query.toString();
      return (await request(
        fetchImpl,
        token,
        suffix.length > 0 ? `${BASE}/formats?${suffix}` : `${BASE}/formats`,
      )) as PrintFormat[];
    },
    async getFormat(id: string): Promise<PrintFormat> {
      return (await request(
        fetchImpl,
        token,
        `${BASE}/formats/${encodeURIComponent(id)}`,
      )) as PrintFormat;
    },
    async updateFormat(id: string, patch: PrintFormatPatch): Promise<PrintFormat> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      })) as PrintFormat;
    },
    async previewFormat(
      id: string,
      input: { entity: string; document_id?: string; sample?: boolean },
      signal?: AbortSignal,
    ): Promise<PreviewResult> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}/preview`, {
        method: "POST",
        body: JSON.stringify(input),
        ...(signal === undefined ? {} : { signal }),
      })) as PreviewResult;
    },
    async renderDocument(id: string, entity: string, documentId: string): Promise<PrintJob> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}/render`, {
        method: "POST",
        body: JSON.stringify({ entity, document_id: documentId }),
      })) as PrintJob;
    },
    async getJob(jobId: string): Promise<PrintJob> {
      return (await request(
        fetchImpl,
        token,
        `${BASE}/jobs/${encodeURIComponent(jobId)}`,
      )) as PrintJob;
    },
    async formatFields(entity: string): Promise<FormatField[]> {
      const query = new URLSearchParams({ entity });
      return (await request(
        fetchImpl,
        token,
        `${BASE}/formats/fields?${query.toString()}`,
      )) as FormatField[];
    },
    async listVersions(id: string): Promise<FormatVersion[]> {
      return (await request(
        fetchImpl,
        token,
        `${BASE}/formats/${encodeURIComponent(id)}/versions`,
      )) as FormatVersion[];
    },
    async restoreVersion(id: string, version: number): Promise<PrintFormat> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}/restore`, {
        method: "POST",
        body: JSON.stringify({ version }),
      })) as PrintFormat;
    },
    async formatHtml(
      id: string,
      input: { entity: string; document_id: string },
    ): Promise<PreviewResult> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}/html`, {
        method: "POST",
        body: JSON.stringify(input),
      })) as PreviewResult;
    },
    async listLogs(entity?: string): Promise<PrintLog[]> {
      const query = new URLSearchParams();
      if (entity) query.set("entity", entity);
      const suffix = query.toString();
      return (await request(
        fetchImpl,
        token,
        suffix.length > 0 ? `${BASE}/logs?${suffix}` : `${BASE}/logs`,
      )) as PrintLog[];
    },
    async renderList(input: {
      entity: string;
      filters?: string;
      order_by?: string;
      columns?: string[];
      limit?: number;
      title?: string;
    }): Promise<PrintBatch> {
      return (await request(fetchImpl, token, `${BASE}/lists/render`, {
        method: "POST",
        body: JSON.stringify(input),
      })) as PrintBatch;
    },
    async renderBatch(input: {
      entity: string;
      document_ids: string[];
      mode?: string;
    }): Promise<PrintBatch> {
      return (await request(fetchImpl, token, `${BASE}/batches/render`, {
        method: "POST",
        body: JSON.stringify({ mode: "combined", ...input }),
      })) as PrintBatch;
    },
    async getBatch(batchId: string): Promise<PrintBatch> {
      return (await request(
        fetchImpl,
        token,
        `${BASE}/batches/${encodeURIComponent(batchId)}`,
      )) as PrintBatch;
    },
  };
}

export type PrintingClient = ReturnType<typeof createPrintingClient>;
