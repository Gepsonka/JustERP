/**
 * The built app with the menu of every module (issue #622). `navigation.json` is
 * that menu as the manifests declare it; `tools/ci/check_navigation_icons.py`
 * keeps it equal to them.
 */
import { readFileSync } from "node:fs";
import type { Page, Route } from "@playwright/test";
import { stubAuth } from "../e2e/auth-stubs.js";
import { expect, test } from "../e2e/hermetic.js";
import { customerListView, customerMeta } from "../src/test/fixtures.js";

interface Entry {
  section: string;
  label: string;
  path: string;
  icon?: string;
}

const menu = JSON.parse(readFileSync(new URL("./navigation.json", import.meta.url), "utf8")) as {
  navigation: Entry[];
  enabled_modules: string[];
};

/** A name no build knows, as a module installed later may bring one. */
const unknown: Entry = {
  section: "Core",
  label: "Mystery",
  path: "/app/test.Mystery",
  icon: "NoSuchIcon",
};
const entries = [unknown, ...menu.navigation];
const FALLBACK = "svg.lucide-circle-question-mark";

function json(route: Route, body: unknown): Promise<void> {
  return route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function installBackend(page: Page): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  // Every record type looks like a customer: the lists only have to open.
  await page.route("**/api/v1/meta/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/meta/navigation")) {
      return json(route, { navigation: entries, enabled_modules: menu.enabled_modules });
    }
    if (path.includes("/views/")) return json(route, customerListView);
    return json(route, customerMeta);
  });
  await page.route("**/api/v1/resource/**", (route) =>
    json(route, { items: [], next_cursor: null }),
  );
  // The module pages this spec opens: compliance's exports and the print log.
  await page.route("**/api/v1/m/compliance/**", (route) => json(route, []));
  await page.route("**/api/v1/m/printing/logs**", (route) => json(route, []));
}

test("the built app opens the menu of every module and a module's page", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  await installBackend(page);

  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();

  const sidebar = page.getByRole("navigation", { name: "Primary" });
  const home = sidebar.getByRole("link", { name: "Home", exact: true });
  // A crashed app says why here, not as a click that times out.
  await expect(home.or(page.getByRole("alert")).first()).toBeVisible();
  expect(errors).toEqual([]);

  // The start page draws every entry's icon as a tile.
  await home.click();
  const tiles = page.getByRole("main");
  await expect(tiles.locator(`a[href="${unknown.path}"] ${FALLBACK}`)).toBeVisible();
  await expect(tiles.locator(FALLBACK)).toHaveCount(1);

  for (const section of new Set(entries.map((entry) => entry.section))) {
    await sidebar.getByRole("link", { name: section, exact: true }).click();
    for (const entry of entries.filter((one) => one.section === section)) {
      const link = sidebar.locator(`ul ul a[href="${entry.path}"]`);
      await expect(link, `${section} / ${entry.label}`).toBeVisible();
      if (entry.icon === undefined) continue;
      await expect(link.locator("svg")).toBeVisible();
      // Only the unknown name gets the question mark.
      await expect(link.locator(FALLBACK), entry.icon).toHaveCount(entry === unknown ? 1 : 0);
    }
  }

  await sidebar.getByRole("link", { name: "Administration", exact: true }).click();
  await sidebar.getByRole("link", { name: "Print Log", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Print Log" })).toBeVisible();
  await expect(page.getByText("No prints yet.")).toBeVisible();

  expect(errors).toEqual([]);
});
