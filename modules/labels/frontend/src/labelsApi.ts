/** The label routes (`/api/v1/m/labels`) and their shapes. */
import { problemMessage, useSessionStore } from "@justerp/engine";
import type { Definition, LocalText } from "./definition.js";

const API = "/api/v1/m/labels";
const RESOURCE = "/api/v1/resource/labels";

export interface TemplateSummary {
  key: string;
  title: LocalText;
  entity: string;
  shipped: boolean;
  changed: boolean;
  disabled: boolean;
  per_row: boolean;
  problem: string | null;
  can_print: boolean;
}

export interface TemplateDetail extends TemplateSummary {
  definition: Definition;
  row_id: string | null;
  version: number | null;
  orphans: string[];
}

export interface TemplateInput {
  title: string;
  entity: string;
  definition: Definition;
  disabled: boolean;
  version: number | null;
}

export interface EntityOption {
  key: string;
  label: string;
}

export interface FieldOption {
  path: string;
  label: string;
  type: string;
}

export interface FieldOffer {
  tables: FieldOption[];
  fields: FieldOption[];
}

export interface Stock {
  id: string;
  title: string;
  kind: "roll" | "sheet";
  columns: number;
  rows: number;
  /** Decimals arrive as text. */
  width_mm: string;
  height_mm: string;
  orientation: "portrait" | "landscape";
}

export interface Issue {
  code: string;
  level: "error" | "warning";
  element: string;
  params: Record<string, string>;
  row: number | null;
}

export interface Preview {
  /** PNG, base64. */
  image: string;
  width_mm: number;
  height_mm: number;
  issues: Issue[];
  hidden: string[];
  sample: boolean;
}

export interface LabelRow {
  document_id: string;
  row_id: string | null;
  title: string;
  copies: number;
}

export interface LabelRows {
  rows: LabelRow[];
  max_copies: number;
  max_labels: number;
}

export interface PrintRequest {
  entity: string;
  template: string;
  stock_id: string;
  format: "pdf" | "zpl";
  dpi: 203 | 300 | null;
  start: number;
  rows: { document_id: string; row_id: string | null; copies: number }[];
}

export interface PrintJob {
  id: string;
  status: "queued" | "rendering" | "done" | "failed";
  entity: string;
  /** A shipped template has a title per language. */
  template: LocalText;
  stock: string;
  format: "pdf" | "zpl";
  dpi: number | null;
  labels: number;
  document_count: number;
  documents: { id: string; title: string }[];
  requested_by: string;
  created_at: string;
  finished_at: string | null;
  /** Why it failed; the texts are `labels.jobs.error.*`. */
  error: "expired" | "no_file" | "not_printable" | "too_heavy" | null;
  own: boolean;
}

/** Where the rows come from: documents by id, or a list with its filters. */
export type PrintSource =
  { documentIds: string[] } | { filters?: Record<string, unknown>; orderBy?: string };

/**
 * Call a route with the session of the person. Errors carry the `detail`,
 * which says what is wrong; the title only says that something is.
 */
async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = useSessionStore.getState().accessToken;
  const response = await fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
    },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const problem = (body ?? {}) as Record<string, unknown>;
    const detail = typeof problem.detail === "string" ? problem.detail : "";
    throw new Error(detail || problemMessage(problem, `HTTP ${response.status}`));
  }
  return body as T;
}

function send<T>(path: string, method: string, body: unknown): Promise<T> {
  return call<T>(path, { method, body: JSON.stringify(body) });
}

export const labelKeys = {
  all: ["labels"] as const,
  templates: (entity?: string) => ["labels", "templates", entity ?? null] as const,
  template: (key: string) => ["labels", "template", key] as const,
  stocks: ["labels", "stocks"] as const,
  jobs: ["labels", "jobs"] as const,
};

export function listTemplates(entity?: string): Promise<TemplateSummary[]> {
  const query = entity === undefined ? "" : `?entity=${encodeURIComponent(entity)}`;
  return call(`${API}/templates${query}`);
}

export function getTemplate(key: string): Promise<TemplateDetail> {
  return call(`${API}/templates/${encodeURIComponent(key)}`);
}

export function saveTemplate(key: string | null, input: TemplateInput): Promise<TemplateDetail> {
  return key === null
    ? send(`${API}/templates`, "POST", input)
    : send(`${API}/templates/${encodeURIComponent(key)}`, "PUT", input);
}

/** Delete a template of one's own, or the changes to a shipped one. */
export function deleteTemplateRow(rowId: string, version: number): Promise<unknown> {
  return send(`${RESOURCE}.LabelTemplate/${encodeURIComponent(rowId)}`, "DELETE", { version });
}

export function listEntities(language: string): Promise<EntityOption[]> {
  return call(`${API}/entities?language=${encodeURIComponent(language)}`);
}

export function listFields(
  entity: string,
  rows: string | null,
  language: string,
): Promise<FieldOffer> {
  const query = new URLSearchParams({ entity, language });
  if (rows !== null) query.set("rows", rows);
  return call(`${API}/fields?${query.toString()}`);
}

/** The stock one may choose from: rolls first, small labels first. */
export async function listStocks(): Promise<Stock[]> {
  const query = new URLSearchParams({
    filters: JSON.stringify({ field: "disabled", op: "=", value: false }),
    limit: "200",
  });
  const page = await call<{ items: Stock[] }>(`${RESOURCE}.LabelStock?${query.toString()}`);
  return page.items.sort(
    (a, b) =>
      a.kind.localeCompare(b.kind) || a.title.localeCompare(b.title, undefined, { numeric: true }),
  );
}

/** What to start with: a plain roll, one label wide, if there is one. */
export function defaultStock(stocks: Stock[]): Stock | undefined {
  return stocks.find((item) => item.kind === "roll" && item.columns === 1) ?? stocks[0];
}

export function previewTemplate(input: {
  entity: string;
  definition: Definition;
  stock_id: string;
  document_id?: string;
}): Promise<Preview> {
  return send(`${API}/templates/preview`, "POST", input);
}

export function listRows(
  entity: string,
  template: string,
  source: PrintSource,
): Promise<LabelRows> {
  const selection =
    "documentIds" in source
      ? { document_ids: source.documentIds }
      : {
          ...(source.filters === undefined ? {} : { filters: JSON.stringify(source.filters) }),
          ...(source.orderBy === undefined ? {} : { order_by: source.orderBy }),
        };
  return send(`${API}/rows`, "POST", { entity, template, ...selection });
}

export function previewPrint(request: PrintRequest, show: number): Promise<Preview> {
  return send(`${API}/preview`, "POST", { ...request, show });
}

export function startPrint(request: PrintRequest): Promise<PrintJob> {
  return send(`${API}/jobs`, "POST", request);
}

export function getJob(id: string): Promise<PrintJob> {
  return call(`${API}/jobs/${encodeURIComponent(id)}`);
}

export function listJobs(before?: string): Promise<PrintJob[]> {
  const query = new URLSearchParams({ limit: "50" });
  if (before !== undefined) query.set("before", before);
  return call(`${API}/jobs?${query.toString()}`);
}

/** Fetch a short-lived link to the finished file and let the browser save it. */
export async function downloadJob(id: string): Promise<void> {
  const file = await call<{ url: string; filename: string }>(
    `${API}/jobs/${encodeURIComponent(id)}/file`,
  );
  const anchor = document.createElement("a");
  anchor.href = file.url;
  anchor.download = file.filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}
