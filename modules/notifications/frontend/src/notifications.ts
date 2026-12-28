/**
 * Notification inbox react-query wrappers (issues #54, #225).
 *
 * Ported from the kernel's `apps/web/src/engine/notifications.ts` on
 * the held `pi/issue-54` branch: the bell polls the unread count while
 * the shell is open (the backend has no realtime channel for the
 * inbox), the history page paginates behind `next_cursor`, and every
 * mutation refreshes the badge plus both list filters.
 */
import { MY_FILES_KEY, useSessionStore } from "@justerp/engine";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import {
  deleteNotification,
  getEmailPreference,
  getUnreadCount,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  notificationKeys,
  setEmailPreference,
  type NotificationItem,
  type NotificationListResponse,
} from "./notificationsApi.js";

/** Inbox page size for the notification list (issue #54). */
export const NOTIFICATION_PAGE_SIZE = 20;

/**
 * Where a linked notification lands: the page or the record it points at,
 * or the inbox history page when it has neither.
 */
export function notificationTarget(item: {
  link_entity: string | null;
  link_id: string | null;
  link_page?: string | null;
}): string {
  if (item.link_page) return item.link_page;
  if (item.link_entity !== null && item.link_id !== null) {
    return `/app/${item.link_entity}/${item.link_id}`;
  }
  return "/app/notifications";
}

/** The texts of a notification, or what to say when they are gone. */
export function notificationTexts(
  item: NotificationItem,
  t: (key: string) => string,
): { subject: string; body: string } {
  return item.emptied_at === null
    ? { subject: item.subject, body: item.body_text }
    : { subject: t("copies.removed"), body: "" };
}

/** How often the unread badge re-checks while the shell is open. */
export const UNREAD_POLL_MS = 60_000;

/**
 * Notification inbox, newest first (issue #54). Keyset-paginated:
 * `fetchNextPage` follows `next_cursor` behind the "Load older"
 * button. Gated on sign-in like every other resource hook.
 */
export function useNotifications(unreadOnly: boolean) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useInfiniteQuery({
    queryKey: notificationKeys.list({ unreadOnly }),
    enabled: tenantId !== null,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }): Promise<NotificationListResponse> =>
      listNotifications({
        limit: NOTIFICATION_PAGE_SIZE,
        ...(pageParam === undefined ? {} : { cursor: pageParam }),
        ...(unreadOnly ? { unreadOnly: true } : {}),
        signal,
      }),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
}

/**
 * Unread count for the header bell badge (issue #54). Polls while the
 * shell is mounted — the backend has no realtime channel for the
 * inbox, so a quiet minute cadence keeps the badge fresh without
 * hammering the API.
 */
export function useUnreadCount() {
  const tenantId = useSessionStore((state) => state.tenantId);
  const queryClient = useQueryClient();
  const unread = useQuery({
    queryKey: notificationKeys.unread(),
    enabled: tenantId !== null,
    refetchInterval: UNREAD_POLL_MS,
    queryFn: ({ signal }) => getUnreadCount({ signal }),
  });
  // Not the count: it stays the same when another notice was read meanwhile.
  const newest = unread.data?.newest_id;
  const before = useRef(newest);
  useEffect(() => {
    // The new notice may be about a finished file, and the page may be open.
    if (newest && before.current !== undefined && newest !== before.current) {
      void queryClient.invalidateQueries({ queryKey: MY_FILES_KEY });
    }
    before.current = newest;
  }, [newest, queryClient]);
  return unread;
}

function invalidateInbox(client: ReturnType<typeof useQueryClient>): void {
  void client.invalidateQueries({ queryKey: notificationKeys.all });
}

/** Mark one inbox row read; the badge and both list filters refresh. */
export function useMarkNotificationRead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => markNotificationRead(id),
    onSuccess: () => invalidateInbox(queryClient),
  });
}

/** Mark every unread inbox row read. */
export function useMarkAllNotificationsRead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => markAllNotificationsRead(),
    onSuccess: () => invalidateInbox(queryClient),
  });
}

/** Delete one inbox row. */
export function useDeleteNotification() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => deleteNotification(id),
    onSuccess: () => invalidateInbox(queryClient),
  });
}

/** The caller's email opt-out preference (issue #54). */
export function useEmailPreference() {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: notificationKeys.emailPreference(),
    enabled: tenantId !== null,
    queryFn: ({ signal }) => getEmailPreference({ signal }),
  });
}

/** Opt notification email in or out for the caller. */
export function useSetEmailPreference() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (emailEnabled: boolean) => setEmailPreference(emailEnabled),
    onSuccess: () => invalidateInbox(queryClient),
  });
}
