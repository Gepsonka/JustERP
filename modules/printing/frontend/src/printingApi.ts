/**
 * Typed client for the printing module API (`/api/v1/m/printing/...`).
 *
 * The shell owns auth: callers pass the bearer token (or a fetch
 * carrying it) so this package stays usable in tests and embeds.
 * Errors surface as {@link PrintingApiError} with the HTTP status, so
 * the editor can tell 403 (not an admin) from 404 and 409 apart.
 */
export class PrintingApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "PrintingApiError";
    this.status = status;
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
  paper_size: string;
  orientation: string;
  margin_top_mm: number;
  margin_bottom_mm: number;
  margin_left_mm: number;
  margin_right_mm: number;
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
  paper_size?: string;
  orientation?: string;
  margin_top_mm?: number;
  margin_bottom_mm?: number;
  margin_left_mm?: number;
  margin_right_mm?: number;
  is_default?: boolean;
  disabled?: boolean;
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

export interface PrintJob {
  job_id: string;
  status: "queued" | "rendering" | "done" | "failed";
  entity: string;
  document_id: string;
  format_id: string;
  format_version: number;
  document_version: number;
  error: string | null;
  download_url: string | null;
  pdf_size: number | null;
}

const BASE = "/api/v1/m/printing";

async function request(
  fetchImpl: typeof fetch,
  token: string | null,
  path: string,
  init?: RequestInit,
): Promise<unknown> {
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
    const message =
      typeof body === "object" && body !== null && "title" in body
        ? String((body as { title: unknown }).title)
        : `printing API: HTTP ${response.status}`;
    throw new PrintingApiError(response.status, message);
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
    ): Promise<PreviewResult> {
      return (await request(fetchImpl, token, `${BASE}/formats/${encodeURIComponent(id)}/preview`, {
        method: "POST",
        body: JSON.stringify(input),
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
  };
}

export type PrintingClient = ReturnType<typeof createPrintingClient>;
