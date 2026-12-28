import type { Page, Route } from "@playwright/test";
import { stubAuth } from "./auth-stubs.js";
import { stubFeatureVerdicts, stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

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
  can_export: true,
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
  await stubAuth(page);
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
  await stubFrontendModulesEmpty(page);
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
  await page.route("**/api/v1/reporting/run/report/**", async (route) => json(route, 200, PAYLOAD));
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

/**
 * Sign in straight to the reports. The default landing page is the company
 * list, whose metadata is not stubbed here: it crashed whenever it got as far
 * as loading before the test had moved on.
 */
async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Freporting");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/reporting$/);
}

test("reporting list runs a saved report and exports CSV", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") {
      errors.push(message.text());
    }
  });
  const backend = await installBackend(page);
  await signIn(page);

  await expect(page.locator("#reports-title")).toBeVisible();
  await expect(page.getByText("Widgets by status")).toBeVisible();

  await page.getByRole("button", { name: /run/i }).first().click();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page.getByText("Active")).toBeVisible();

  await page.getByRole("button", { name: /bar/i }).click();
  await expect(page.getByRole("img", { name: "Widgets by status" })).toBeVisible();

  await page.getByRole("button", { name: /csv/i }).click();
  await expect.poll(() => backend.exportPosts.length, { timeout: 15000 }).toBeGreaterThan(0);
  expect(errors).toEqual([]);
});
