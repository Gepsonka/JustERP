import { expect, type Page, type Route } from "@playwright/test";
import { test } from "@playwright/test";
import { customerFormView, customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubFeatureVerdicts } from "./fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";

const SUPABASE_USER = {
  id: "user-1",
  email: "test@example.com",
  aud: "authenticated",
  created_at: new Date().toISOString(),
};
const SESSION = {
  access_token: "e2e-token",
  token_type: "bearer",
  expires_in: 3600,
  refresh_token: "e2e-refresh",
  user: SUPABASE_USER,
};

const ENTITY = "test.Customer";
const LINK_ID = "22222222-2222-2222-2222-222222222222";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface FakeNotification {
  id: string;
  created_at: string;
  read_at: string | null;
}

/** Stateful inbox backend for the bell + history page (issues #54, #225). */
async function installBackend(page: Page): Promise<{
  preferencePuts: { email_enabled: boolean }[];
}> {
  const inbox: FakeNotification[] = [
    { id: "notif-1", created_at: "2026-10-20T10:00:00Z", read_at: null },
  ];
  const preferencePuts: { email_enabled: boolean }[] = [];
  let emailEnabled = true;

  const row = (item: FakeNotification) => ({
    id: item.id,
    created_at: item.created_at,
    template: "comment_mentioned",
    subject: "Alice mentioned you",
    body_text: "Alice mentioned you on Acme Corp",
    body_html: null,
    link_entity: "core.Company",
    link_id: LINK_ID,
    read_at: item.read_at,
  });

  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, {
      user_id: "user-1",
      tenant_id: "tenant-1",
      roles: ["Tenant Admin"],
    }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/theme**", async (route) => {
    if (route.request().method() === "GET") {
      return json(route, 200, { mode: "light" });
    }
    return route.fallback();
  });
  await page.route("**/api/v1/meta/theme/mode**", async (route) =>
    json(route, 200, { mode: "light" }),
  );
  // Generic fallback first: later registrations win, so specific routes below win.
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return route.fallback();
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerFormView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });
  await stubEmptyActivity(page);
  // Specific meta endpoints after the generic catch-all (later
  // registrations win): navigation for the shell menu and features for
  // slot/route gating, otherwise the generic metadata shape would answer
  // them and the shell would hide every gated control.
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [{ section: "Sales", label: "Customers", path: `/app/${ENTITY}` }],
      enabled_modules: ["notifications"],
    }),
  );
  await stubFeatureVerdicts(page, [
    { id: "views.kanban", available: true, provider: "core" },
    { id: "views.calendar", available: true, provider: "core" },
    { id: "comments", available: true, provider: "core" },
    { id: "themes", available: true, provider: "core" },
    { id: "attachments.upload", available: true, provider: "core" },
    { id: "notifications.send", available: true, provider: "notifications" },
    { id: "notifications.inbox", available: true, provider: "notifications" },
    { id: "notifications.email", available: true, provider: "notifications" },
  ]);
  // Predicate, not a glob: the list carries `?limit=`/`cursor` query params
  // that an exact `**/api/v1/notifications` glob would not match.
  await page.route(
    (url) => url.pathname.endsWith("/notifications"),
    async (route) => {
      const url = new URL(route.request().url());
      const unreadOnly = url.searchParams.get("unread_only") === "true";
      const items = inbox.filter((item) => !unreadOnly || item.read_at === null).map(row);
      return json(route, 200, { items, next_cursor: null });
    },
  );
  await page.route("**/api/v1/notifications/unread-count", async (route) =>
    json(route, 200, {
      count: inbox.filter((item) => item.read_at === null).length,
    }),
  );
  await page.route("**/api/v1/notifications/email-preference", async (route) => {
    if (route.request().method() === "PUT") {
      const payload = route.request().postDataJSON() as { email_enabled: boolean };
      emailEnabled = payload.email_enabled;
      preferencePuts.push({ email_enabled: emailEnabled });
    }
    return json(route, 200, { email_enabled: emailEnabled });
  });
  await page.route("**/api/v1/notifications/read-all", async (route) => {
    const marked = inbox.filter((item) => item.read_at === null).length;
    for (const item of inbox) item.read_at = "2026-10-20T11:00:00Z";
    return json(route, 200, { marked });
  });
  await page.route("**/api/v1/notifications/*/read", async (route) => {
    const id = route.request().url().split("/").at(-2) ?? "";
    const found = inbox.find((item) => item.id === id);
    if (found === undefined) return json(route, 404, { title: "not found" });
    found.read_at = "2026-10-20T11:00:00Z";
    return json(route, 200, row(found));
  });
  // Predicate, not a `notifications/*` glob: the glob would also match
  // `/notifications/unread-count` and — last registration wins — steal it.
  await page.route(
    (url) =>
      url.pathname.startsWith("/api/v1/notifications/") &&
      !url.pathname.endsWith("/read") &&
      !url.pathname.endsWith("unread-count") &&
      !url.pathname.endsWith("email-preference") &&
      !url.pathname.endsWith("read-all"),
    async (route) => {
      if (route.request().method() !== "DELETE") return route.fallback();
      const id = route.request().url().split("/").pop() ?? "";
      const index = inbox.findIndex((item) => item.id === id);
      if (index === -1) return json(route, 404, { title: "not found" });
      inbox.splice(index, 1);
      return route.fulfill({ status: 204, body: "" });
    },
  );
  return { preferencePuts };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

async function runNotificationsFlow(
  page: Page,
  width: number,
  scheme: "light" | "dark",
): Promise<void> {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  const backend = await installBackend(page);
  await signIn(page);
  // Wait for the feature verdicts so the mobile Alerts entry knows the
  // inbox is available before it is tapped (otherwise it keeps the
  // neutral toast and the history heading never appears).
  await page.waitForResponse(/\/api\/v1\/meta\/features/);

  if (width < 768) {
    // Narrow viewports have no header bell; the bottom Alerts tab opens the inbox.
    await page.getByRole("button", { name: "Alerts" }).click();
  } else {
    // The header bell carries the unread badge; its preview links onward.
    await page.getByRole("button", { name: "Notifications, 1 unread" }).click();
    await expect(page.getByRole("menuitem", { name: /alice mentioned you/i })).toBeVisible();
    await page.getByRole("menuitem", { name: /view all/i }).click();
  }
  await expect(page.getByRole("heading", { name: "Notifications" })).toBeVisible();

  // The history row links to the mentioned record.
  const rowLink = page.getByRole("link", { name: /alice mentioned you/i });
  await expect(rowLink).toHaveAttribute("href", `/app/core.Company/${LINK_ID}`);

  // Unread-only filter hides the row once it is read.
  await page.getByRole("button", { name: "Unread only" }).click();
  await page.getByRole("button", { name: "Mark read" }).click();
  await expect(page.getByText("No unread notifications.")).toBeVisible();
  await page.getByRole("button", { name: "Show all" }).click();
  await expect(page.getByRole("link", { name: /alice mentioned you/i })).toBeVisible();

  // The email opt-out round-trips through the preference endpoint.
  const optOut = page.getByRole("checkbox", { name: /email me about mentions/i });
  await expect(optOut).toBeChecked();
  await optOut.click();
  await expect(optOut).not.toBeChecked();
  expect(backend.preferencePuts).toEqual([{ email_enabled: false }]);

  // Deleting the last row lands on the empty state.
  await page.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("No notifications yet.")).toBeVisible();

  expect(errors).toEqual([]);
}

test("notifications bell and inbox on desktop (light)", async ({ page }) => {
  await runNotificationsFlow(page, 1280, "light");
});

test("notifications bell and inbox on desktop (dark)", async ({ page }) => {
  await runNotificationsFlow(page, 1280, "dark");
});

test("notifications bell and inbox at 375px (light)", async ({ page }) => {
  await runNotificationsFlow(page, 375, "light");
});

test("notifications bell and inbox at 375px (dark)", async ({ page }) => {
  await runNotificationsFlow(page, 375, "dark");
});
