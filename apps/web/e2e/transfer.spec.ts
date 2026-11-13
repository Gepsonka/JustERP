/**
 * Import/export flows from the list toolbar (issues #52, #223), fully mocked
 * backend: export a list (columns, filters, sanitization) and import with
 * a mapping change plus an error report download. The buttons arrive through
 * the `{entity}.list.toolbar` slot owned by the import_export module.
 * Matrix: 1280px and 375px
 * in light and dark (`PLAYWRIGHT_PORT` keeps parallel checkouts apart).
 */
import { readFile } from "node:fs/promises";
import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { customerListView, customerMeta, customerRecords } from "../src/test/fixtures.js";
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

const PREVIEW = {
  job: {
    id: "job-1",
    tenant_id: "tenant-1",
    kind: "import",
    entity_key: ENTITY,
    status: "preview",
    requested_by: "user-1",
    file_name: "customers.csv",
    content_type: "text/csv",
    total_rows: 2,
    done_rows: 0,
    failed_rows: 0,
    expires_at: new Date(Date.now() + 86_400_000).toISOString(),
    summary: null,
    has_result: false,
  },
  columns: ["Customer name", "Email", "Phone"],
  suggested_mapping: { "Customer name": "customer_name", Email: "email", Phone: null },
  fields: [
    { name: "customer_name", label: "Customer name", type: "data", required: true },
    { name: "email", label: "Email", type: "data", required: false },
    { name: "phone", label: "Phone", type: "data", required: false },
    { name: "status", label: "Status", type: "select", required: false },
  ],
  rows: [
    {
      row: 2,
      values: { customer_name: "Acme", email: "acme@example.com", phone: null },
      errors: [],
    },
    {
      row: 3,
      values: { customer_name: "Globex", email: "globex@example.com", phone: null },
      errors: [],
    },
  ],
  validation: { valid: 2, invalid: 0 },
};

const RUN_RESULT = {
  job_id: "job-1",
  status: "done",
  summary: { created: 1, updated: 0, failed: 1, total: 2, truncated_report: false },
  has_error_report: true,
};

const EXPORT_START = {
  job_id: "job-9",
  status: "done",
  summary: { rows: 2, format: "csv", truncated: false },
};

const EXPORT_CSV =
  'customer_name,email,status\nAcme,acme@example.com,Active\n\'=HYPERLINK("https://evil.example","x"),evil@example.com,Lead\n';

const ERROR_CSV = 'row,field,message\n3,email,"email: must be unique"\n';

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** Hermetic backend: Supabase Auth + compiled metadata + list + transfer. */
async function installBackend(page: Page): Promise<void> {
  void page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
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
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const viewType = match?.[2] ?? null;
    if (viewType === null) return json(route, 200, customerMeta);
    return json(route, 200, viewType === "form" ? undefined : customerListView);
  });
  await page.route("**/api/v1/resource/**", async (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 405, body: "" });
    return json(route, 200, { items: customerRecords, next_cursor: null });
  });
  await page.route("**/api/v1/import_export/import/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (method === "POST" && url.pathname.endsWith("/run")) return json(route, 200, RUN_RESULT);
    if (method === "POST") return json(route, 201, PREVIEW);
    if (url.pathname.endsWith("/errors")) {
      return route.fulfill({
        status: 200,
        contentType: "text/csv",
        headers: { "content-disposition": 'attachment; filename="customer-errors.csv"' },
        body: ERROR_CSV,
      });
    }
    return json(route, 200, { ...PREVIEW.job, status: "done" });
  });
  await page.route("**/api/v1/import_export/export/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (method === "POST") return json(route, 200, EXPORT_START);
    if (url.pathname.endsWith("/download")) {
      return route.fulfill({
        status: 200,
        contentType: "text/csv",
        headers: { "content-disposition": 'attachment; filename="customer.csv"' },
        body: EXPORT_CSV,
      });
    }
    return json(route, 200, { ...EXPORT_START, status: "done" });
  });
  // The Activity panel mounts on record views; the list catch-all above
  // would otherwise answer its timeline/comments paths with documents.
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

const FLOWS: { width: number; scheme: "light" | "dark"; label: string }[] = [
  { width: 1280, scheme: "light", label: "1280px light" },
  { width: 1280, scheme: "dark", label: "1280px dark" },
  { width: 375, scheme: "light", label: "375px light" },
  { width: 375, scheme: "dark", label: "375px dark" },
];

test.describe("import and export", () => {
  for (const flow of FLOWS) {
    test(`exports the list with sanitized cells (${flow.label})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: flow.scheme });
      await page.setViewportSize({ width: flow.width, height: 800 });
      const errors: string[] = [];
      page.on("console", (message) => {
        if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
          errors.push(message.text());
        }
      });
      await installBackend(page);
      await signIn(page);
      await page.goto(`/app/${ENTITY}`);
      await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

      await page.getByRole("button", { name: "Export", exact: true }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText(/current order/)).toBeVisible();
      await dialog.getByRole("button", { name: "Export", exact: true }).click();
      await expect(dialog.getByText("Exported 2 rows as CSV.")).toBeVisible();

      const [download] = await Promise.all([
        page.waitForEvent("download"),
        dialog.getByRole("button", { name: "Download file" }).click(),
      ]);
      expect(download.suggestedFilename()).toBe("customer.csv");
      const path = await download.path();
      expect(path).not.toBeNull();
      const content = await readFile(path as string, "utf-8");
      expect(content).toContain("customer_name");
      expect(content).toContain("Acme");
      // Formula-injection guard: the export neutralizes the cell (#52 §5).
      expect(content).toContain("'=HYPERLINK");
      expect(errors).toEqual([]);
    });

    test(`imports with a mapping change and an error report (${flow.label})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: flow.scheme });
      await page.setViewportSize({ width: flow.width, height: 800 });
      const errors: string[] = [];
      page.on("console", (message) => {
        if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
          errors.push(message.text());
        }
      });
      await installBackend(page);
      await signIn(page);
      await page.goto(`/app/${ENTITY}`);
      await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

      await page.getByRole("button", { name: "Import", exact: true }).click();
      const dialog = page.getByRole("dialog");
      await dialog.locator("#import-file").setInputFiles({
        name: "customers.csv",
        mimeType: "text/csv",
        buffer: Buffer.from("Customer name,Email,Phone\nAcme,acme@example.com,\n"),
      });
      await dialog.getByRole("button", { name: "Upload and preview" }).click();
      await expect(dialog.getByText("2 sample rows look valid.")).toBeVisible();

      // Change the Phone mapping from skipped to the phone field.
      await dialog.getByLabel("Phone").click();
      await page.getByRole("option", { name: "Phone" }).click();
      await dialog.getByRole("button", { name: "Continue" }).click();

      await dialog.getByRole("button", { name: "Run import" }).click();
      await expect(dialog.getByText("1 created, 1 failed, of 2 rows.")).toBeVisible();

      const [download] = await Promise.all([
        page.waitForEvent("download"),
        dialog.getByRole("button", { name: "Download error report" }).click(),
      ]);
      expect(download.suggestedFilename()).toBe("customer-errors.csv");
      const path = await download.path();
      expect(path).not.toBeNull();
      const content = await readFile(path as string, "utf-8");
      expect(content.split("\n")[0]).toBe("row,field,message");
      expect(errors).toEqual([]);
    });
  }
});
