import { useSessionStore } from "@justerp/engine";

/** Plain-object headers only: they are spread into the merged header object. */
type ApiRequestInit = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

async function apiFetch(path: string, init?: ApiRequestInit): Promise<Response> {
  const token = useSessionStore.getState().accessToken;
  return fetch(path, {
    ...init,
    headers: {
      ...(init?.headers ?? {}),

      ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
    },
  });
}

/** A lead as the generic resource API returns it (flat document). */
export interface LeadDocument {
  id: string;
  name: string;
  lead_name: string;
  company: string | null;
  status: string;
  converted_opportunity: string | null;
  converted_customer: string | null;
  converted_contact: string | null;
}

/** One created-document pointer from the conversion result body. */
export interface ConvertedRef {
  id: string;
  name: string;
}

/** The conversion result body (`POST /api/v1/m/crm/leads/{id}/convert`). */
export interface ConvertLeadResult {
  lead: ConvertedRef;
  opportunity: ConvertedRef;
  customer: ConvertedRef | null;
  contact: ConvertedRef | null;
}

async function parseJson(response: Response): Promise<Record<string, unknown>> {
  const body = (await response.json()) as unknown;
  return typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
}

function problemMessage(body: Record<string, unknown>, fallback: string): string {
  const title = body.title;
  return typeof title === "string" && title.length > 0 ? title : fallback;
}

export async function fetchLead(leadId: string, signal?: AbortSignal): Promise<LeadDocument> {
  const response = await apiFetch(`/api/v1/resource/crm.Lead/${encodeURIComponent(leadId)}`, {
    signal,
  });
  if (!response.ok) throw new Error(`lead: HTTP ${response.status}`);
  return (await response.json()) as LeadDocument;
}

export async function convertLead(leadId: string): Promise<ConvertLeadResult> {
  const response = await apiFetch(`/api/v1/m/crm/leads/${encodeURIComponent(leadId)}/convert`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({}),
  });
  const body = await parseJson(response);
  if (response.status === 409) {
    throw new Error(problemMessage(body, "This lead is already converted."));
  }
  if (!response.ok) throw new Error(problemMessage(body, `convert: HTTP ${response.status}`));
  return body as unknown as ConvertLeadResult;
}
