/**
 * Live hint helpers (`ARCHITECTURE.md` §17.3).
 *
 * Live updates are **invalidation hints, not data**: the worker publishes a
 * minimal `{ entity, id, version, event }` message per change with no field
 * values, and the shell refetches through the API so all four permission
 * layers apply. These helpers are pure (channel naming, hint validation);
 * the subscription itself lives in `apps/web/src/engine/realtime.ts`,
 * which streams them over the API's server-sent events endpoint.
 */

/** A validated invalidation hint from a live hint message. */
export interface RealtimeHint {
  entity: string;
  id: string;
  version: number;
  event: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * Private, tenant-scoped live channel for one entity
 * (`tenant:<tenant_id>:<entity>`). The SSE stream enforces the tenant
 * scope server-side from the caller's bearer token, so a hint channel
 * can never leak across tenants.
 */
export function realtimeChannelName(tenantId: string, entity: string): string {
  return `tenant:${tenantId}:${entity}`;
}

/**
 * Validate an unknown live payload as an invalidation hint. Returns
 * the hint, or `null` when the payload is not a hint (wrong shape, missing
 * fields). Extra keys are ignored — but never forwarded: callers pass only
 * the four hint fields to the invalidator, so field values can never leak
 * through the realtime path even if a publisher misbehaves.
 */
export function parseRealtimeHint(payload: unknown): RealtimeHint | null {
  if (!isRecord(payload)) return null;
  const { entity, id, version, event } = payload;
  if (typeof entity !== "string" || entity === "") return null;
  if (typeof id !== "string" || id === "") return null;
  if (typeof version !== "number" || !Number.isInteger(version)) return null;
  if (typeof event !== "string" || event === "") return null;
  return { entity, id, version, event };
}
