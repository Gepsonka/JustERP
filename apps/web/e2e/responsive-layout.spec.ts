import { expect, test, type Page, type Route } from "@playwright/test";
import { customerFormView, customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import {
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubLanguagesEnglish,
  stubSharesDenied,
  stubStringsEmpty,
  stubTenantThemeAbsent,
  stubThemeMode,
} from "./fixtures.js";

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

/** Long title: wraps the form header at 800px, fits the 1280px breadcrumb. */
const LONG_TITLE = "Acme Manufacturing International Consolidated";
const SHORT_TITLE = "Globex";

const records: Record<string, unknown>[] = [
  {
    id: "rec-1",
    name: "CUST-00001",
    customer_name: LONG_TITLE,
    email: "acme@example.com",
    status: "Active",
    version: 2,
  },
  {
    id: "rec-2",
    name: "CUST-00002",
    customer_name: SHORT_TITLE,
    email: "globex@example.com",
    status: "Lead",
    version: 1,
  },
];

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** Hermetic backend: sign-in plus metadata, form view and record detail. */
async function installBackend(page: Page): Promise<void> {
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
    // The meta catch-all below must not swallow the navigation payload:
    // without it the shell falls back to the navigation-error state and
    // the breadcrumb degrades to "Home" only.
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Entities", label: "Customer", path: "/app/test.Customer" }],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerFormView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    // Kanban/calendar views are not part of this backend: 404 so the view
    // hook falls back instead of parsing entity metadata as a view.
    if (url.pathname.includes("/views/")) return json(route, 404, { title: "not found" });
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const tail = url.pathname.replace(/^\/api\/v1\/resource\//, "").split("/");
    if (tail.length === 2 && route.request().method() === "GET") {
      const record = records.find((item) => String(item["id"]) === tail[1]);
      if (record !== undefined) return json(route, 200, record);
      return json(route, 404, { title: "not found" });
    }
    return json(route, 200, { items: records, next_cursor: null });
  });
  // The panel feeds on the documented empty shapes, not document lists.
  await stubEmptyActivity(page);
  // Cross-cutting shell endpoints probed on boot (issue #306): stub them
  // so no request falls through to a real server and 401s the fake token.
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubTenantThemeAbsent(page);
  await stubThemeMode(page);
  await stubLanguagesEnglish(page);
  await stubStringsEmpty(page);
  // Record forms probe the share right for the More menu; none granted here.
  await stubSharesDenied(page);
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

/** No page-level horizontal overflow at the given viewport. */
async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  // Wait for the translated chrome (cf84301): a raw message key (e.g. the
  // mobile tab's `shell.nav.mobile_me`) is far wider than its translation
  // and would fail the overflow check on a slow first paint.
  await expect(page.locator("body")).not.toContainText("shell.nav.");
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

test("record identifiers use the naming-series name", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await installBackend(page);
  await signIn(page);

  // List rows caption the naming-series `name`, never the UUID.
  await expect(page.getByText("CUST-00001")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("rec-1");

  // Form header chip shows the `name`; the breadcrumb ends on the title.
  await page.goto("/app/test.Customer/rec-2");
  await expect(page.getByRole("heading", { name: SHORT_TITLE })).toBeVisible();
  await expect(page.getByText("CUST-00002")).toBeVisible();
  const crumbs = page.getByLabel("Breadcrumb");
  const last = crumbs.locator("li").last();
  await expect(last.getByText(SHORT_TITLE)).toBeVisible();
  // The last crumb is the current page: never truncated, fully visible.
  // (Measure the span against the viewport: the `li` itself may size to
  // the ellipsis of a clipped middle crumb, which is not this element.)
  const lastSpan = last.locator("span").first();
  await expect(lastSpan).not.toHaveClass(/truncate/);
  const lastBox = await lastSpan.boundingBox();
  expect(lastBox).not.toBeNull();
  expect(lastBox!.x + lastBox!.width).toBeLessThanOrEqual(1280);
  // Middle crumbs carry the ellipsis treatment.
  await expect(crumbs.locator("li").nth(1).locator("span").first()).toHaveClass(/truncate/);
});

test("form header wraps without overlapping the first card at 800px", async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 900 });
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/test.Customer/rec-1");
  const title = page.getByRole("heading", { name: LONG_TITLE });
  await expect(title).toBeVisible();

  const titleBox = await title.boundingBox();
  const firstCard = page.locator('[aria-label="Main"]');
  await expect(firstCard).toBeVisible();
  const cardBox = await firstCard.boundingBox();
  expect(titleBox).not.toBeNull();
  expect(cardBox).not.toBeNull();
  // The (possibly wrapped) title stays above the first card: no overlap.
  expect(titleBox!.y + titleBox!.height).toBeLessThanOrEqual(cardBox!.y + 1);
  await expectNoHorizontalOverflow(page);
});

test("list, form, tenant dialog and palette fit a 375px viewport", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await installBackend(page);
  await signIn(page);

  // List: Import/Export wrap with the other actions (they work now, #52),
  // New stays, nothing overflows.
  await expect(page.getByRole("button", { name: "Import" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Export" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New" }).first()).toBeVisible();
  await expectNoHorizontalOverflow(page);

  // The bottom tab bar is reachable without scrolling.
  const tabBar = page.getByRole("navigation", { name: "Mobile" });
  await expect(tabBar).toBeVisible();
  const tabBox = await tabBar.boundingBox();
  expect(tabBox).not.toBeNull();
  expect(tabBox!.y + tabBox!.height).toBeLessThanOrEqual(812);

  // Form page fits too.
  await page.goto("/app/test.Customer/rec-2");
  await expect(page.getByRole("heading", { name: SHORT_TITLE })).toBeVisible();
  await expectNoHorizontalOverflow(page);

  // Tenant dialog fits and closes from its overlay.
  await page.getByRole("button", { name: "Open header menu" }).click();
  const menu = page.getByRole("dialog", { name: "Header menu" });
  await menu.getByRole("button", { name: "Switch tenant" }).click();
  const tenantDialog = page.getByRole("dialog", { name: "Switch tenant" });
  await expect(tenantDialog).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await page
    .locator(".bg-overlay")
    .last()
    .click({ position: { x: 10, y: 10 } });
  await expect(tenantDialog).toBeHidden();

  // Palette fits, dims the page, and closes from its overlay.
  await page.getByRole("button", { name: "Open header menu" }).click();
  await page
    .getByRole("dialog", { name: "Header menu" })
    .getByRole("button", {
      name: "Open command palette",
    })
    .click();
  const palette = page.getByRole("dialog", { name: "Command palette" });
  await expect(palette).toBeVisible();
  await expectNoHorizontalOverflow(page);
  const overlay = page.locator(".bg-overlay").last();
  await expect(overlay).toBeVisible();
  const backdrop = await overlay.evaluate((node) => ({
    color: getComputedStyle(node).backgroundColor,
  }));
  // Token black at 80% element opacity: the dimming is really rendered.
  // (Polled: the overlay fades in, so the first frames read near zero.)
  expect(backdrop.color).toBe("rgb(0, 0, 0)");
  await expect
    .poll(async () => overlay.evaluate((node) => getComputedStyle(node).opacity), {
      timeout: 5000,
    })
    .toBe("0.8");
  await overlay.click({ position: { x: 10, y: 10 } });
  await expect(palette).toBeHidden();
});

test("fields flow into columns with the activity panel beside them", async ({ page }) => {
  await installBackend(page);
  await signIn(page);

  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/app/test.Customer/rec-2");
    const nameBox = await page.getByLabel(/Customer name/).boundingBox();
    const emailBox = await page.getByLabel(/Email/).boundingBox();
    expect(nameBox).not.toBeNull();
    expect(emailBox).not.toBeNull();
    // Auto-fit, min 240px: the first two fields share a row at both widths.
    expect(Math.abs(nameBox!.y - emailBox!.y)).toBeLessThan(8);
    expect(emailBox!.x).toBeGreaterThan(nameBox!.x);

    // The activity panel sits to the right of the form and collapses.
    const activity = page.getByRole("complementary", { name: "Activity" });
    await expect(activity).toBeVisible();
    const activityBox = await activity.boundingBox();
    expect(activityBox!.x).toBeGreaterThan(emailBox!.x + emailBox!.width);
    await page.getByRole("button", { name: "Hide activity" }).click();
    await expect(activity).toBeHidden();
    await page.getByRole("button", { name: "Show activity" }).click();
    await expect(activity).toBeVisible();
  }

  // Single-field "Notes" section: the visible card title carries the name;
  // the control label is still associated but visually hidden.
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/app/test.Customer/rec-2");
  const area = page.getByRole("textbox", { name: "Notes" });
  const labelClass = await area.evaluate((node) => {
    const label = node.id ? document.querySelector(`label[for="${node.id}"]`) : null;
    return label?.className ?? "";
  });
  expect(labelClass).toMatch(/sr-only/);
});
