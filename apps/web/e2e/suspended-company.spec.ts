/** Signed in and unable to work: a suspended company, or none at all (issue #397). */
import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { ORDER } from "../src/test/orderFixtures.js";
import { e2eToken } from "./auth-stubs.js";
import { expect, test } from "./hermetic.js";
import { installOrders } from "./order-backend.js";

const ACME = { id: "tenant-1", name: "Acme", slug: "acme" };
const BETA = { id: "tenant-2", name: "Beta", slug: "beta" };

interface World {
  suspended: string[];
  current: string;
}

async function install(page: Page, world: World) {
  await installOrders(page, "light", { signedIn: true });
  await page.route("**/auth/token**", (route) =>
    route.fulfill({ json: { token: e2eToken(world.current) } }),
  );
  await page.route("**/api/v1/me", (route) =>
    world.suspended.includes(world.current)
      ? route.fulfill({
          status: 403,
          contentType: "application/problem+json",
          json: { type: "tenant_suspended", title: "Company suspended", status: 403 },
        })
      : route.fulfill({
          json: { user_id: "user-1", tenant_id: world.current, roles: [], platform_admin: false },
        }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    route.fulfill({
      json: [ACME, BETA].map((tenant) => ({
        ...tenant,
        current: tenant.id === world.current,
        status: world.suspended.includes(tenant.id) ? "suspended" : "active",
      })),
    }),
  );
  await page.route("**/api/v1/session/switch-tenant", (route) => {
    world.current = (route.request().postDataJSON() as { tenant_id: string }).tenant_id;
    return route.fulfill({ status: 204 });
  });
}

test("a suspended company has a page with a way out", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await install(page, { suspended: [ACME.id], current: ACME.id });
  await page.goto(`/app/${ORDER}`);

  await expect(page.getByRole("heading", { name: "This company is suspended" })).toBeVisible();
  await expect(page.getByText("Acme", { exact: true })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  await page.getByRole("button", { name: "Switch company" }).click();
  await page.getByRole("button", { name: "Switch", exact: true }).click();
  await expect(page.getByRole("heading", { name: "This company is suspended" })).toHaveCount(0);
  await expect(page.getByRole("main")).toContainText("ORD-0001");
});

test("signing out works there", async ({ page }) => {
  await install(page, { suspended: [ACME.id, BETA.id], current: ACME.id });
  await page.goto(`/app/${ORDER}`);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
});

test("somebody no company lets in is told so", async ({ page }) => {
  await install(page, { suspended: [], current: "" });
  await page.goto(`/app/${ORDER}`);
  await expect(
    page.getByRole("heading", { name: "You have no access to a company" }),
  ).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("on a phone one switches from the menu, whose dialog outlives it", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await install(page, { suspended: [], current: ACME.id });
  await page.goto(`/app/${ORDER}`);
  await page.getByRole("button", { name: "Open header menu" }).click();
  const menu = page.getByRole("dialog", { name: "Header menu" });
  await menu.getByRole("button", { name: "Switch company Acme acme" }).click();

  // Behind the dialog the menu has no role, so only the DOM tells when its
  // closing animation is over. The dialog is still there then.
  await expect(page.locator('[aria-label="Header menu"]')).toHaveCount(0);
  const dialog = page.getByRole("dialog", { name: "Switch company" });
  await expect(dialog).toBeVisible();
  await dialog.getByText("Beta").click();
  await dialog.getByRole("button", { name: "Switch", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await page.getByRole("button", { name: "Open header menu" }).click();
  await expect(menu.getByRole("button", { name: "Switch company Beta beta" })).toBeVisible();
});
