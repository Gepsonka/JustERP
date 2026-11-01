import { expect, type Page, type Route } from "@playwright/test";
import { test } from "@playwright/test";
import { stubFeatureVerdicts } from "./fixtures.js";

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

const REPORT = {
  id: "11111111-1111-1111-1111-111111111111",
  title: "Widgets by status",
  kind: "builder",
  entity_key: "test.Widget",
  query_name: null,
  definition: { fields: ["widget_name"], limit: 50 },
};

const PAYLOAD = {
  entity: "test.Widget",
  columns: [
    { name: "status", label: "status" },
    { name: "value", label: "value" },
  ],
  rows: [
    { status: "Active", value: 3 },
    { status: "Lead", value: 1 },
  ],
  groups: [
    { key: "Active", label: "Active", value: 3, values: [3] },
    { key: "Lead", label: "Lead", value: 1, values: [1] },
  ],
  truncated: false,
  total_rows: 2,
};

async function installBackend(page: Page): Promise<{ exportPosts: unknown[] }> {
  const exportPosts: unknown[] = [];
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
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
  await page.route("**/api/v1/meta/theme**", async (route) => {
    if (route.request().method() === "GET") return json(route, 200, { mode: "light" });
    return route.fallback();
  });
  await page.route("**/api/v1/meta/theme/mode**", async (route) =>
    json(route, 200, { mode: "light" }),
  );
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    if (/\/api\/v1\/resource\/reporting\.Report\/.+/.test(url.pathname)) {
      return json(route, 200, REPORT);
    }
    return json(route, 200, { items: [REPORT], next_cursor: null });
  });
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) return route.fallback();
    return json(route, 200, {});
  });
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Reporting", label: "Reports", path: "/reporting" },
        { section: "Reporting", label: "Dashboards", path: "/reporting/dashboards" },
      ],
      enabled_modules: ["reporting"],
    }),
  );
  await stubFeatureVerdicts(page, [{ id: "reporting.builder", available: true }]);
  await page.route("**/api/v1/meta/languages", async (route) =>
    json(route, 200, {
      languages: [{ code: "en", name: "English", english_name: "English", direction: "ltr" }],
      default_language: null,
      allowed_languages: ["en"],
      current: "en",
    }),
  );
  await page.route("**/api/v1/meta/strings**", async (route) =>
    json(route, 200, { language: "en", strings: {} }),
  );
  await page.route("**/api/v1/reporting/reports/query", async (route) =>
    json(route, 200, { reports: [] }),
  );
  await page.route("**/api/v1/reporting/run/report/**", async (route) =>
    json(route, 200, PAYLOAD),
  );
  await page.route("**/api/v1/reporting/runs", async (route) => {
    if (route.request().method() === "POST") {
      exportPosts.push(route.request().postDataJSON());
      return json(route, 202, { run_id: "run-1", status: "pending", kind: "export" });
    }
    return route.fallback();
  });
  await page.route("**/api/v1/reporting/runs/**", async (route) => {
    if (route.request().url().endsWith("/download")) {
      return json(route, 200, { download_url: "http://127.0.0.1/files/report.csv" });
    }
    return json(route, 200, {
      run_id: "run-1",
      status: "done",
      kind: "export",
      format: "csv",
      total_rows: 2,
      result_size: 42,
      error: null,
    });
  });
  return { exportPosts };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test("reporting list runs a saved report and exports CSV", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  const backend = await installBackend(page);
  await signIn(page);

  await page.goto("/reporting");
  await expect(page.locator("#reports-title")).toBeVisible();
  await expect(page.getByText("Widgets by status")).toBeVisible();

  await page.getByRole("button", { name: /run/i }).first().click();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page.getByText("Active")).toBeVisible();

  await page.getByRole("button", { name: /bar/i }).click();
  await expect(page.getByRole("img", { name: "Widgets by status" })).toBeVisible();

  await page.getByRole("button", { name: /csv/i }).click();
  await expect
    .poll(() => backend.exportPosts.length, { timeout: 15000 })
    .toBeGreaterThan(0);
  expect(errors).toEqual([]);

});
