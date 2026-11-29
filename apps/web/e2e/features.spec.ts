import type { Page, Route } from "@playwright/test";
import { customerKanbanView, customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubFeatureVerdicts, type FeatureVerdictStub } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const CUSTOMER = "test.Customer";
const SUPABASE_USER = {
  id: "user-1",
  email: "admin@example.com",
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

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/**
 * Hermetic backend for the feature-gating spec: auth, tenant session,
 * one navigation entry, customer metadata with a Kanban layout, empty
 * rows, and per-test feature verdicts (registered before the meta
 * catch-all, which would otherwise answer `/features` with metadata).
 */
async function installFeaturesBackend(page: Page, verdicts: FeatureVerdictStub[]): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [{ section: "Sales", label: "Customers", path: "/app/test.Customer" }],
    }),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/views/kanban")) return json(route, 200, customerKanbanView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/calendar")) return json(route, 404, { title: "not found" });
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await stubEmptyActivity(page);
  // Verdicts last: later registrations win over the meta catch-all, so
  // `/features` answers with verdicts instead of customer metadata.
  await stubFeatureVerdicts(page, verdicts);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("admin@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

const KANBAN_OFF: FeatureVerdictStub[] = [
  { id: "views.kanban", available: false, provider: "core", reason: "off" },
  { id: "views.calendar", available: false, provider: "core", reason: "off" },
];

const KANBAN_ON: FeatureVerdictStub[] = [
  { id: "views.kanban", available: true, provider: "core" },
  { id: "views.calendar", available: true, provider: "core" },
];

test("feature off hides the Kanban button while the list still works", async ({ page }) => {
  await installFeaturesBackend(page, KANBAN_OFF);
  await signIn(page);
  await page.goto(`/app/${CUSTOMER}`);

  await expect(page.getByRole("button", { name: "List", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Kanban", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Calendar", exact: true })).toHaveCount(0);
});

test("feature on shows the Kanban button again", async ({ page }) => {
  await installFeaturesBackend(page, KANBAN_ON);
  await signIn(page);
  await page.goto(`/app/${CUSTOMER}`);

  await expect(page.getByRole("button", { name: "Kanban", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Kanban", exact: true }).click();
  await expect(page.getByRole("button", { name: "List", exact: true })).toBeVisible();
});
