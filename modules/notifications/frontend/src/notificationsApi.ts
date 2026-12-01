/**
 * Typed client for the notifications module API (issues #54, #225).
 *
 * Shapes mirror `erp_notifications.api` (served at the stable
 * `api_prefix` `/api/v1/notifications/...`): inbox list, unread count,
 * mark-read, mark-all-read, delete, and the email opt-out. The shell
 * owns auth — the bearer token comes from the session store exactly
 * like the webhooks module client — and failures surface as engine
 * `ApiError`, so the bell and the inbox page share the kernel's error
 * renderer.
 */
import { ApiError, useSessionStore } from "@justerp/engine";

/** Stable module mount (manifest `api_prefix`, issue #225). */
const BASE = "/api/v1/notifications";

/** One inbox row (`GET /api/v1/notifications`, issue #54). */
export interface NotificationItem {
  id: string;
  template: string;
  subject: string;
  body_text: string;
  body_html: string | null;
  link_entity: string | null;
  link_id: string | null;
  read_at: string | null;
  created_at: string;
}

/** Keyset page of inbox rows; `next_cursor` ends the feed. */
export interface NotificationListResponse {
  items: NotificationItem[];
  next_cursor: string | null;
}

/** Notification inbox cache keys (`/api/v1/notifications`, issue #225). */
export const notificationKeys = {
  all: ["notifications"] as const,
  lists: () => [...notificationKeys.all, "list"] as const,
  list: (params: { unreadOnly: boolean }) =>
    [...notificationKeys.lists(), params.unreadOnly ? "unread" : "all"] as const,
  unread: () => [...notificationKeys.all, "unread-count"] as const,
  emailPreference: () => [...notificationKeys.all, "email-preference"] as const,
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

async function request<T>(path: string, init?: ApiRequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: authHeaders(
      init?.body !== undefined ? { "content-type": "application/json" } : init?.headers,
    ),
  });
  if (!res.ok) {
    let message = `Request failed: ${res.status}`;
    try {
      const body = (await res.json()) as { title?: unknown; message?: unknown };
      if (typeof body.title === "string" && body.title.length > 0) message = body.title;
      else if (typeof body.message === "string" && body.message.length > 0) message = body.message;
    } catch {
      /* keep the status fallback */
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/**
 * Notification inbox, newest first (issue #54). Keyset-paginated:
 * pass `next_cursor` back as `cursor`. `unreadOnly` filters to
 * unread rows. Only the caller's own rows are ever returned.
 */
export function listNotifications(params?: {
  limit?: number;
  cursor?: string;
  unreadOnly?: boolean;
  signal?: AbortSignal;
}): Promise<NotificationListResponse> {
  const query = new URLSearchParams();
  if (params?.limit !== undefined) query.set("limit", String(params.limit));
  if (params?.cursor !== undefined) query.set("cursor", params.cursor);
  if (params?.unreadOnly === true) query.set("unread_only", "true");
  const suffix = query.toString();
  return request<NotificationListResponse>(suffix.length > 0 ? `?${suffix}` : "", {
    signal: params?.signal,
  });
}

/** Number of unread inbox rows for the badge (issue #54). */
export function getUnreadCount(options?: { signal?: AbortSignal }): Promise<{ count: number }> {
  return request<{ count: number }>("/unread-count", { signal: options?.signal });
}

/** Mark one inbox row read; returns the row's new `read_at`. */
export function markNotificationRead(id: string): Promise<{ read_at: string | null }> {
  return request<{ read_at: string | null }>(`/${encodeURIComponent(id)}/read`, {
    method: "POST",
  });
}

/** Mark every unread inbox row read. */
export function markAllNotificationsRead(): Promise<{ marked: number }> {
  return request<{ marked: number }>("/read-all", { method: "POST" });
}

/** Delete one inbox row (the email outbox row is unlinked, never lost). */
export function deleteNotification(id: string): Promise<void> {
  return request<undefined>(`/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** Whether notification email is enabled for the caller (default true). */
export function getEmailPreference(options?: {
  signal?: AbortSignal;
}): Promise<{ email_enabled: boolean }> {
  return request<{ email_enabled: boolean }>("/email-preference", {
    signal: options?.signal,
  });
}

/** Opt notification email in or out for the caller. */
export function setEmailPreference(emailEnabled: boolean): Promise<{ email_enabled: boolean }> {
  return request<{ email_enabled: boolean }>("/email-preference", {
    method: "PUT",
    body: JSON.stringify({ email_enabled: emailEnabled }),
  });
}
