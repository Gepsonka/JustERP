import { postOnce, sendModuleRequest } from "@justerp/engine";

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

export async function fetchLead(leadId: string, signal?: AbortSignal): Promise<LeadDocument> {
  const response = await sendModuleRequest(
    `/api/v1/resource/crm.Lead/${encodeURIComponent(leadId)}`,
    {
      signal,
    },
  );
  if (!response.ok) throw new Error(`lead: HTTP ${response.status}`);
  return (await response.json()) as LeadDocument;
}

/** Convert the lead; a lead that is converted already is a 409 with the server's message. */
export function convertLead(leadId: string): Promise<ConvertLeadResult> {
  return postOnce<ConvertLeadResult>(
    `/api/v1/m/crm/leads/${encodeURIComponent(leadId)}/convert`,
    {},
  );
}
