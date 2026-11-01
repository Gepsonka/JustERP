import { defineFrontendModule } from "@justerp/engine";
import { NotificationsBell } from "./NotificationsBell.js";
import { NotificationsMobileTab } from "./NotificationsMobileTab.js";
import { NotificationsPage } from "./NotificationsPage.js";
import {
  deleteNotification,
  getEmailPreference,
  getUnreadCount,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  notificationKeys,
  setEmailPreference,
} from "./notificationsApi.js";
import {
  NOTIFICATION_PAGE_SIZE,
  notificationTarget,
  UNREAD_POLL_MS,
  useDeleteNotification,
  useEmailPreference,
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
  useSetEmailPreference,
  useUnreadCount,
} from "./notifications.js";

export {
  deleteNotification,
  getEmailPreference,
  getUnreadCount,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  NOTIFICATION_PAGE_SIZE,
  notificationTarget,
  notificationKeys,
  NotificationsBell,
  NotificationsMobileTab,
  NotificationsPage,
  setEmailPreference,
  UNREAD_POLL_MS,
  useDeleteNotification,
  useEmailPreference,
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
  useSetEmailPreference,
  useUnreadCount,
};
export type { NotificationItem, NotificationListResponse } from "./notificationsApi.js";

export default defineFrontendModule({
  name: "notifications",
  slots: {
    "app.header.actions": NotificationsBell,
    "app.mobile.tabs": NotificationsMobileTab,
  },
  routes: [
    {
      path: "/app/notifications",
      component: NotificationsPage as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      feature: "notifications.inbox",
    },
  ],
  actions: [],
  navigation: [],
});
