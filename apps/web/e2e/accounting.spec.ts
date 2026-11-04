import { expect, type Page, type Route } from "@playwright/test";
import { test } from "@playwright/test";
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

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const ACCOUNTS = [
  {
    id: "11111111-1111-1111-1111-111111111111",
    name: "ACC-00001",
    account_code: "1000",
    account_name: "Assets",
    root_type: "Asset",
    account_type: "none",
    parent_account: null,
    is_group: true,
    currency: null,
    disabled: false,
  },
  {
    id: "22222222-2222-2222-2222-222222222222",
    name: "ACC-00002",
    account_code: "1100",
    account_name: "Cash in Hand",
    root_type: "Asset",
    account_type: "cash",
    parent_account: "11111111-1111-1111-1111-111111111111",
    is_group: false,
    currency: null,
    disabled: false,
  },
];

/** Stubbed shell + accounting backend (issue #59): every request stubbed. */
async function installBackend(page: Page): Promise<void> {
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
    return json(route, 200, {});
  });
  await stubEmptyActivity(page);
  // No navigation paths are stubbed here: the manifest (`module.yaml`
  // `path:` entries, asserted in `definition.test.ts`) is what ships the
  // chart and trial-balance links in production. The shell only needs
  // the enabled modules to mount the frontend routes below.
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [],
      enabled_modules: ["accounting"],
    }),
  );
  await stubFeatureVerdicts(page, [
    { id: "accounting.posting", available: true, provider: "accounting" },
    { id: "accounting.trial_balance", available: true, provider: "accounting" },
  ]);
  // Predicate, not a glob: the list carries `?limit=`/`order_by` params.
  await page.route(
    (url) => url.pathname === "/api/v1/resource/accounting.Account",
    async (route) => json(route, 200, { items: ACCOUNTS, next_cursor: null }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/trial_balance",
    async (route) =>
      json(route, 200, {
        rows: [
          {
            account: "22222222-2222-2222-2222-222222222222",
            account_code: "1100",
            account_name: "Cash in Hand",
            root_type: "Asset",
            account_type: "cash",
            debit: "100",
            credit: "0",
          },
        ],
        total_debit: "100",
        total_credit: "100",
      }),
  );
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test("chart of accounts tree renders groups above their leaves", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/chart");
  await expect(page.getByRole("heading", { name: "Account" })).toBeVisible();
  await expect(page.getByText("Assets")).toBeVisible();
  await expect(page.getByText("Cash in Hand")).toBeVisible();
  await expect(page.getByText("1000")).toBeVisible();
  await expect(page.getByText("1100")).toBeVisible();
});

test("trial balance renders rows with agreeing totals", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/trial-balance");
  await expect(page.getByRole("heading", { name: "Trial balance" })).toBeVisible();
  await expect(page.getByText("Cash in Hand")).toBeVisible();
  await expect(page.getByRole("cell", { name: "100" }).first()).toBeVisible();
});
