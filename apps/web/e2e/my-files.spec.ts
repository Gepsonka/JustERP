import type { Page, Route } from "@playwright/test";
import { customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubAuth } from "./auth-stubs.js";
import { stubFeatureVerdicts, stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const READY = {
  module: "reporting",
  id: "11111111-1111-1111-1111-111111111111",
  made_at: "2026-05-04T12:00:00Z",
  kind: "Report",
  state: "ready",
  entity_key: "crm.Customer",
  record_type: "Customer",
  document_id: null,
  name: "Customers of the northern region by their responsible salesperson",
  format: "csv",
  available_until: "2026-05-11T12:00:00Z",
  problem: null,
  note: "It has 5,000 of 7,000 records.",
  repeatable: true,
};

/** A signed-in person with one finished report; "Export again" adds a second. */
async function installBackend(page: Page): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Sales User"] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  // The list the shell opens after the sign-in; later answers win.
  await page.route("**/api/v1/meta/**", (route) =>
    json(route, 200, route.request().url().includes("/views/") ? customerListView : customerMeta),
  );
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/resource/**", (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/theme/mode**", (route) => json(route, 200, { mode: "light" }));
  await page.route("**/api/v1/meta/navigation", (route) =>
    json(route, 200, { navigation: [], enabled_modules: [] }),
  );
  await stubFeatureVerdicts(page, []);
  const files: object[] = [READY];
  await page.route("**/api/v1/my-files", (route) =>
    json(route, 200, { items: files, next_cursor: null, incomplete: false }),
  );
  await page.route("**/api/v1/my-files/reporting/*/download", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/csv",
      headers: { "Content-Disposition": 'attachment; filename="customers.csv"' },
      body: "name\nAcme\n",
    }),
  );
  await page.route("**/api/v1/my-files/reporting/*/repeat", (route) => {
    files.unshift({
      ...READY,
      id: "22222222-2222-2222-2222-222222222222",
      state: "waiting",
      available_until: null,
      repeatable: false,
    });
    return route.fulfill({ status: 204 });
  });
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("finished files are found from the user's menu", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.getByRole("button", { name: "User menu" }).click();
  await page.getByRole("menuitem", { name: "My files" }).click();
  await expect(page).toHaveURL(/\/app\/files$/);

  const row = page.getByRole("listitem").filter({ hasText: READY.name });
  const saving = page.waitForEvent("download");
  await row.getByRole("button", { name: /^Download/ }).click();
  expect((await saving).suggestedFilename()).toBe("customers.csv");

  const again = row.getByRole("button", { name: /^Export again/ });
  await again.click();
  await expect(page.getByText("In progress")).toBeVisible();
  // The button is not disabled meanwhile, so a keyboard stays where it was.
  await expect(again).toBeFocused();
  await expect(row).toHaveCount(2);
});

test("the page fits a phone and is used with a finger", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await installBackend(page);
  await signIn(page);
  await page.getByRole("button", { name: "Open header menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "My files" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  const buttons = page.getByRole("listitem").getByRole("button");
  await expect(buttons).toHaveCount(2);
  for (const button of await buttons.all()) {
    const box = await button.boundingBox();
    expect(box?.height).toBeGreaterThanOrEqual(44);
    expect((box?.x ?? 999) + (box?.width ?? 999)).toBeLessThanOrEqual(375);
  }
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(375);
});
