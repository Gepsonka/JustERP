import type { Page, Route } from "@playwright/test";
import { customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { expect, test } from "./hermetic.js";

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

/** Metadata with no groupable `select` field: contributes no chart. */
const NOTE_META = {
  ...customerMeta,
  key: "crm.Note",
  fields: [{ name: "title", type: "data", label: "Title" }],
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface HomeGroups {
  key: string;
  label: string;
  value: number;
}

/**
 * Hermetic backend for `/`: auth, navigation with two apps, metadata, and
 * the aggregate endpoint. Every route the page requests is mocked — CI has
 * no Supabase stack.
 */
async function installHomeBackend(page: Page, groups: HomeGroups[]): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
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
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [
          { section: "Sales", label: "Customers", path: "/app/crm.Customer", icon: "Users" },
          { section: "Sales", label: "Notes", path: "/app/crm.Note", icon: "NotebookPen" },
        ],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    if (url.pathname.includes("/meta/crm.Note")) return json(route, 200, NOTE_META);
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/aggregate")) {
      return json(route, 200, {
        groups,
        total: groups.reduce((sum, group) => sum + group.value, 0),
      });
    }
    return json(route, 200, { items: [], next_cursor: null });
  });
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

const GROUPS: HomeGroups[] = [
  { key: "Active", label: "Active", value: 2 },
  { key: "Lead", label: "Lead", value: 1 },
];

async function runHomeCharts(
  page: Page,
  width: number,
  scheme: "light" | "dark",
  groups: HomeGroups[],
): Promise<void> {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  await installHomeBackend(page, groups);
  await signIn(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Home", exact: true })).toBeVisible();

  // Apps tiles come from the navigation response, with Lucide icons.
  // The rail carries the same entries, so tile queries stay scoped to
  // the apps section (whose tile names append the section label).
  const apps = page.locator('section[aria-labelledby="home-apps-heading"]');
  await expect(page.getByRole("heading", { name: "Your apps", exact: true })).toBeVisible();
  await expect(apps.getByRole("link", { name: "Customers Sales" }).locator("svg")).toBeVisible();

  if (groups.length === 0) {
    await expect(
      page.getByText("Charts will appear here when there is data to summarize."),
    ).toBeVisible();
    await expect(page.getByRole("img")).toHaveCount(0);
  } else {
    // The donut card renders the live aggregate with an accessible name,
    // a legend, and a data-table toggle (the keyboard path to the values).
    const chart = page.getByRole("img", { name: "Customer by Status" });
    await expect(chart).toBeVisible();
    await expect(page.getByText("Active", { exact: true }).first()).toBeVisible();
    await page.getByRole("button", { name: "Show data" }).click();
    const table = page.getByRole("table");
    await expect(table.getByText("Active", { exact: true })).toBeVisible();
    await expect(table.getByText("Lead", { exact: true })).toBeVisible();
  }

  expect(errors).toEqual([]);
}

test("home charts on desktop (light)", async ({ page }) => {
  await runHomeCharts(page, 1280, "light", GROUPS);
});

test("home charts on desktop (dark)", async ({ page }) => {
  await runHomeCharts(page, 1280, "dark", GROUPS);
});

test("home charts at 375px (light)", async ({ page }) => {
  await runHomeCharts(page, 375, "light", GROUPS);
});

test("home charts at 375px (dark)", async ({ page }) => {
  await runHomeCharts(page, 375, "dark", GROUPS);
});

test("home empty state on desktop (light)", async ({ page }) => {
  await runHomeCharts(page, 1280, "light", []);
});
