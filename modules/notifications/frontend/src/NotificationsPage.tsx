import { formatDateTime, useI18n } from "@justerp/engine";
import { toast } from "@justerp/ui";
import { useState, type JSX } from "react";
import { Link } from "react-router-dom";
import {
  NOTIFICATION_PAGE_SIZE,
  notificationTarget,
  notificationTexts,
  useDeleteNotification,
  useEmailPreference,
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
  useSetEmailPreference,
} from "./notifications.js";
import type { NotificationItem } from "./notificationsApi.js";

function NotificationRow({ item }: { item: NotificationItem }): JSX.Element {
  const { language, t } = useI18n();
  const texts = notificationTexts(item, t);
  const markRead = useMarkNotificationRead();
  const remove = useDeleteNotification();
  const unread = item.read_at === null;
  return (
    <li className={`rounded-md border border-border p-3 ${unread ? "bg-accent/40" : "bg-card"}`}>
      <div className="flex items-start justify-between gap-2">
        <Link
          to={notificationTarget(item)}
          className="min-w-0 flex-1 font-medium hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {texts.subject}
          {unread && (
            <span className="ml-2 rounded-full bg-primary px-2 py-0.5 text-xs text-primary-foreground">
              {t("notifications.inbox.unread")}
            </span>
          )}
        </Link>
        <span className="shrink-0 text-xs text-muted-foreground">
          {formatDateTime(item.created_at, language)}
        </span>
      </div>
      <p className="mt-1 line-clamp-3 text-sm text-muted-foreground">{texts.body}</p>
      <div className="mt-2 flex gap-2">
        {unread && (
          <button
            type="button"
            onClick={() => {
              markRead.mutate(item.id, {
                onError: () => toast(t("notifications.inbox.mark_read_failed")),
              });
            }}
            disabled={markRead.isPending}
            className="text-sm text-primary hover:underline max-md:min-h-[44px] disabled:opacity-50"
          >
            {t("notifications.inbox.mark_read")}
          </button>
        )}
        <button
          type="button"
          onClick={() => {
            remove.mutate(item.id, {
              onError: () => toast(t("notifications.inbox.delete_failed")),
            });
          }}
          disabled={remove.isPending}
          className="text-sm text-muted-foreground hover:underline max-md:min-h-[44px] disabled:opacity-50"
        >
          {t("notifications.inbox.delete")}
        </button>
      </div>
    </li>
  );
}

function EmailPreferenceToggle(): JSX.Element {
  const { t } = useI18n();
  const preference = useEmailPreference();
  const update = useSetEmailPreference();
  if (preference.isPending) return <p role="status">{t("notifications.email.loading")}</p>;
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (preference.isError || preference.data === undefined) {
    return <p role="alert">{t("notifications.email.load_failed")}</p>;
  }
  const enabled = preference.data.email_enabled;
  return (
    <label className="flex cursor-pointer items-center gap-2 text-sm">
      <input
        type="checkbox"
        checked={enabled}
        disabled={update.isPending}
        onChange={() => {
          update.mutate(!enabled, {
            onError: () => toast(t("notifications.email.save_failed")),
          });
        }}
        className="size-4 accent-primary"
      />
      {t("notifications.email.label")}
    </label>
  );
}

/**
 * Notification history (issues #54, #225): the caller's inbox with an
 * unread-only filter, per-row mark-read/delete, mark-all-read, a
 * "Load older" pager, and the email opt-out. Rows link to the record
 * they point at when one is attached. An empty inbox (or a failed
 * load) says so instead of rendering a blank page.
 */
export function NotificationsPage(): JSX.Element {
  const { t } = useI18n();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const inbox = useNotifications(unreadOnly);
  const markAll = useMarkAllNotificationsRead();
  const items = inbox.data?.pages.flatMap((page) => page.items) ?? [];
  const hasMore = inbox.hasNextPage;

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">{t("notifications.inbox.title")}</h1>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setUnreadOnly((current) => !current)}
            aria-pressed={unreadOnly}
            className="rounded-md border border-input px-3 py-1.5 text-sm hover:bg-accent max-md:min-h-[44px]"
          >
            {t(unreadOnly ? "notifications.inbox.show_all" : "notifications.inbox.unread_only")}
          </button>
          <button
            type="button"
            onClick={() => {
              markAll.mutate(undefined, {
                onError: () => toast(t("notifications.inbox.mark_all_read_failed")),
              });
            }}
            disabled={markAll.isPending}
            className="rounded-md border border-input px-3 py-1.5 text-sm hover:bg-accent max-md:min-h-[44px] disabled:opacity-50"
          >
            {t("notifications.inbox.mark_all_read")}
          </button>
        </div>
      </div>
      <EmailPreferenceToggle />
      {inbox.isPending && <p role="status">{t("notifications.inbox.loading")}</p>}
      {inbox.isError && (
        <p role="alert">
          {t("notifications.inbox.load_failed")}{" "}
          <button type="button" onClick={() => inbox.refetch()} className="underline">
            {t("notifications.inbox.retry")}
          </button>
        </p>
      )}
      {inbox.isSuccess && items.length === 0 && (
        <p role="status" className="rounded-md border border-border p-6 text-center">
          {t(unreadOnly ? "notifications.inbox.none_unread" : "notifications.inbox.none")}
        </p>
      )}
      {items.length > 0 && (
        <ul className="flex flex-col gap-2">
          {items.map((item) => (
            <NotificationRow key={item.id} item={item} />
          ))}
        </ul>
      )}
      {hasMore && (
        <button
          type="button"
          onClick={() => void inbox.fetchNextPage()}
          disabled={inbox.isFetchingNextPage}
          className="self-center rounded-md border border-input px-4 py-2 text-sm hover:bg-accent max-md:min-h-[44px] disabled:opacity-50"
        >
          {inbox.isFetchingNextPage
            ? t("notifications.inbox.loading_more")
            : t("notifications.inbox.load_older", { count: NOTIFICATION_PAGE_SIZE })}
        </button>
      )}
    </div>
  );
}
