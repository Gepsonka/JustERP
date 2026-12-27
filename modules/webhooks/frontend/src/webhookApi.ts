import { sendModuleRequest } from "@justerp/engine";

export interface DeliveryEntry {
  delivery_id: string;
  event_id: string;
  event_type: string;
  status: "pending" | "failed" | "succeeded" | "dead";
  attempts: number;
  next_attempt_at: string | null;
  last_status_code: number | null;
  last_error: string | null;
  /** Since when its content is gone; it cannot be sent again. */
  emptied_at: string | null;
  created_at: string;
  updated_at: string;
}

export async function fetchEventTypes(signal?: AbortSignal): Promise<string[]> {
  const response = await sendModuleRequest("/api/v1/webhooks/event-types", { signal });
  if (!response.ok) throw new Error(`event types: HTTP ${response.status}`);
  const body = (await response.json()) as { event_types?: unknown };
  return Array.isArray(body.event_types)
    ? body.event_types.filter((item): item is string => typeof item === "string")
    : [];
}

export async function fetchDeliveries(subscriptionId: string): Promise<{
  secretConfigured: boolean;
  deliveries: DeliveryEntry[];
}> {
  const response = await sendModuleRequest(
    `/api/v1/webhooks/subscriptions/${encodeURIComponent(subscriptionId)}/deliveries`,
  );
  if (!response.ok) throw new Error(`deliveries: HTTP ${response.status}`);
  const body = (await response.json()) as {
    secret_configured?: boolean;
    deliveries?: DeliveryEntry[];
  };
  return {
    secretConfigured: body.secret_configured === true,
    deliveries: Array.isArray(body.deliveries) ? body.deliveries : [],
  };
}

export async function sendTestEvent(subscriptionId: string): Promise<void> {
  const response = await sendModuleRequest(
    `/api/v1/webhooks/subscriptions/${encodeURIComponent(subscriptionId)}/test`,
    { method: "POST" },
  );
  if (!response.ok) throw new Error(`test event: HTTP ${response.status}`);
}

export async function redeliver(deliveryId: string): Promise<void> {
  const response = await sendModuleRequest(
    `/api/v1/webhooks/deliveries/${encodeURIComponent(deliveryId)}/redeliver`,
    { method: "POST" },
  );
  if (!response.ok) throw new Error(`redeliver: HTTP ${response.status}`);
}

export async function rotateSecret(subscriptionId: string): Promise<string> {
  const response = await sendModuleRequest(
    `/api/v1/webhooks/subscriptions/${encodeURIComponent(subscriptionId)}/secret/rotate`,
    { method: "POST" },
  );
  if (!response.ok) throw new Error(`rotate secret: HTTP ${response.status}`);
  const body = (await response.json()) as { secret?: unknown };
  if (typeof body.secret !== "string" || body.secret.length === 0) {
    throw new Error("rotate secret: empty secret in response");
  }
  return body.secret;
}
