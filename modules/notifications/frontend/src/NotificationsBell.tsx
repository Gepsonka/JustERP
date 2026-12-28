import { MY_FILES_KEY, useFeature, useI18n } from "@justerp/engine";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  toast,
} from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Bell } from "lucide-react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import {
  notificationTarget,
  notificationTexts,
  useMarkAllNotificationsRead,
  useNotifications,
  useUnreadCount,
} from "./notifications.js";

/** Rows shown in the header dropdown preview (the history page paginates). */
const PREVIEW_ROWS = 5;

/**
 * Header notification menu (issues #54, #225): an unread badge on the
 * bell, a dropdown preview of the newest inbox rows linking to their
 * records, mark-all-read, and a "View all" jump to the history page.
 * Contributed by the notifications module through the
 * `app.header.actions` slot, so a build without the module shows no
 * bell and makes no inbox request. When the inbox fails to load the
 * menu keeps the neutral empty state instead of breaking the header.
 */
export function NotificationsBell(): JSX.Element | null {
  // Gate on the tenant's feature verdict: a tenant that has not enabled the module (or a build without
  // it) must not poll an inbox route that answers 404 for it. The polling hooks live in the inner
  // component so they never run while the feature is unavailable or still loading.
  const { available } = useFeature("notifications.inbox");
  return available ? <NotificationsBellMenu /> : null;
}

function NotificationsBellMenu(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const unread = useUnreadCount();
  const preview = useNotifications(false);
  const markAll = useMarkAllNotificationsRead();

  const count = unread.data?.count ?? 0;
  const rows = preview.data?.pages[0]?.items.slice(0, PREVIEW_ROWS) ?? [];
  const failed = preview.isError && !preview.isPending;

  function handleMarkAllRead(): void {
    markAll.mutate(undefined, {
      onError: () => toast(t("notifications.inbox.mark_all_read_failed")),
    });
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={
            count > 0 ? t("notifications.bell.unread", { count }) : t("notifications.inbox.title")
          }
          className="relative inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <Bell className="size-4" aria-hidden="true" />
          {count > 0 && (
            <span
              aria-hidden="true"
              className="absolute right-1 top-1 flex min-h-5 min-w-5 items-center justify-center rounded-full bg-primary px-1 text-[11px] font-semibold text-primary-foreground"
            >
              {count > 99 ? "99+" : count}
            </span>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80">
        <DropdownMenuLabel>{t("notifications.inbox.title")}</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {failed && (
          <DropdownMenuItem disabled>{t("notifications.inbox.load_failed")}</DropdownMenuItem>
        )}
        {!failed && rows.length === 0 && (
          <DropdownMenuItem disabled>{t("notifications.bell.none")}</DropdownMenuItem>
        )}
        {rows.map((item) => (
          <DropdownMenuItem
            key={item.id}
            onSelect={() => {
              // Going to the page one is on doesn't read it again.
              if (item.link_page) void queryClient.invalidateQueries({ queryKey: MY_FILES_KEY });
              void navigate(notificationTarget(item));
            }}
            className="flex-col items-start gap-0.5"
          >
            <span className="w-full truncate font-medium">
              {item.read_at === null && (
                <span
                  aria-hidden="true"
                  className="mr-1.5 inline-block size-2 rounded-full bg-primary"
                />
              )}
              {notificationTexts(item, t).subject}
            </span>
            <span className="w-full truncate text-xs text-muted-foreground">
              {notificationTexts(item, t).body}
            </span>
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={handleMarkAllRead} disabled={markAll.isPending || count === 0}>
          {t("notifications.inbox.mark_all_read")}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => navigate("/app/notifications")}>
          {t("notifications.bell.view_all")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
