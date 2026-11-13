import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";

const ENTITY = "test.Customer";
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

interface FakeState {
  records: Record<string, unknown>[];
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const ORDER_META = {
  ...customerMeta,
  fields: customerMeta.fields.map((field) =>
    field.name === "status"
      ? {
          ...field,
          options: { choices: ["Draft", "To Receive", "Completed", "Cancelled"] },
        }
      : field,
  ),
};

/**
 * Hermetic backend for the stale-status case (issue #274): auth, navigation,
 * compiled metadata and a mutable in-memory resource API. Mutating
 * `state.records` simulates a receipt completing the order through the API
 * while the web client holds cached copies.
 */
async function installBackend(page: Page, state: FakeState): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );

  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );

  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/meta/navigation") {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Customers", path: "/app/test.Customer" }],
      });
    }
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const viewType = match?.[2] ?? null;
    if (viewType === null) return json(route, 200, ORDER_META);
    if (viewType === "form") return json(route, 200, customerFormView);
    return json(route, 200, customerListView);
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/resource\/(.+?)(?:\/([^/]+))?$/);
    const id = match?.[2] !== undefined ? decodeURIComponent(match[2]) : null;
    if (route.request().method() === "GET" && id === null) {
      return json(route, 200, { items: state.records, next_cursor: null });
    }
    if (route.request().method() === "GET" && id !== null) {
      const found = state.records.find((record) => record["id"] === id);
      if (found === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, found);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  await stubEmptyActivity(page);
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
}

function freshState(): FakeState {
  return {
    records: customerRecords
      .slice(0, 1)
      .map((record) => ({ ...record, status: "To Receive", version: 2 })),
  };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

/** Fail on any console error except a refused realtime connection (no stack). */
function watchConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  return errors;
}

test.describe("stale order status after a receipt (issue #274)", () => {
  test("shows the current status when navigating to the same record again", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

    await page.getByRole("row", { name: /Acme/ }).click();
    await expect(page.getByText("To Receive", { exact: true }).first()).toBeVisible();

    // A receipt completes the order through the API while the client holds
    // cached copies of the list and the form. Like the real receipt hooks
    // (raw SQL), the version stays put: only the status moves.
    const stored = state.records[0] as Record<string, unknown>;
    stored["status"] = "Completed";

    // Back to the list, then to the same URL again: both views must refetch
    // instead of showing the stale "To Receive".
    await page.getByRole("link", { name: "Back to Customer" }).click();
    await expect(page.getByRole("table")).toContainText("Completed");

    await page.getByRole("row", { name: /Acme/ }).click();
    // Both the badge and the status field carry the moved value: the badge
    // reads the document, the field only follows when the clean form adopts
    // the refetch (a dirty form raises the banner instead). The remaining
    // "To Receive" string in the DOM is Radix's aria-hidden native-select
    // mirror, invisible to users and assistive tech, so only visible text
    // is asserted here.
    await expect(page.getByText("Completed", { exact: true }).first()).toBeVisible();
    await expect(page.getByRole("combobox", { name: /Status/ })).toBeVisible();
    await expect(page.getByRole("combobox", { name: /Status/ })).toContainText("Completed");

    expect(errors).toEqual([]);
  });
});
