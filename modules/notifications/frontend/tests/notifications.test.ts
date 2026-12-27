import { describe, expect, it } from "vitest";
import { notificationTarget, notificationTexts } from "../src/notifications.js";
import { notificationKeys, type NotificationItem } from "../src/notificationsApi.js";

describe("notification inbox helpers", () => {
  it("targets the linked record when present, else the history page", () => {
    expect(
      notificationTarget({
        link_entity: "core.Company",
        link_id: "11111111-1111-1111-1111-111111111111",
      }),
    ).toBe("/app/core.Company/11111111-1111-1111-1111-111111111111");
    expect(notificationTarget({ link_entity: null, link_id: null })).toBe("/app/notifications");
  });

  it("targets the page a notice names", () => {
    expect(notificationTarget({ link_entity: null, link_id: null, link_page: "/app/files" })).toBe(
      "/app/files",
    );
  });

  it("keeps inbox cache keys stable", () => {
    expect(notificationKeys.all).toEqual(["notifications"]);
    expect(notificationKeys.list({ unreadOnly: false })).toEqual(["notifications", "list", "all"]);
    expect(notificationKeys.list({ unreadOnly: true })).toEqual([
      "notifications",
      "list",
      "unread",
    ]);
  });

  it("treats a notification row as unread when read_at is null", () => {
    const row = {
      id: "1",
      template: "comment_mentioned",
      subject: "Hi",
      body_text: "hello",
      body_html: null,
      link_entity: null,
      link_id: null,
      read_at: null,
      created_at: "2026-10-20T10:00:00Z",
      emptied_at: null,
    } satisfies NotificationItem;
    expect(row.read_at).toBeNull();
    const t = (key: string): string => key;
    expect(notificationTexts(row, t)).toEqual({ subject: "Hi", body: "hello" });
    const emptied = { ...row, subject: "", body_text: "", emptied_at: "2026-12-27T10:00:00Z" };
    expect(notificationTexts(emptied, t)).toEqual({ subject: "copies.removed", body: "" });
  });
});
