import type { Page, Route } from "@playwright/test";
import { stubAuth } from "./auth-stubs.js";
import { stubFeatureVerdicts, stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

/** Amounts in four currencies on a phone, in both languages (issue #539). */

const json = (route: Route, body: unknown): Promise<void> =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

const CODES = ["HUF", "EUR", "USD", null];

const SALES = {
  can_export: true,
  entity: "sales.SalesOrder",
  group_by: "customer",
  measures: [{ measure: "sum", field: "grand_total", currency: "field" }],
  currencies: CODES.map((currency, index) => ({ currency, records: 9 - index })),
  columns: [],
  rows: [],
  groups: ["Kovács és Társa Kereskedelmi Kft.", "Beta"].flatMap((label, group) =>
    CODES.map((currency, index) => {
      const value = `${(group + 1) * 12345678 + index}.5`;
      return { key: `c${group}`, label, value, values: [value], currency };
    }),
  ),
  truncated: false,
  total_rows: 8,
};

const WIDGETS = [
  { id: "w1", title: "Sales", kind: "number", report_id: "r1", params: {} },
  { id: "w2", title: "By customer", kind: "bar", report_id: "r1", params: {} },
];

async function openDashboard(page: Page, language: "en" | "hu"): Promise<void> {
  let widgets = WIDGETS;
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => json(route, {}));
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/meta/navigation", (route) =>
    json(route, { navigation: [], enabled_modules: ["reporting"] }),
  );
  await stubFeatureVerdicts(page, [{ id: "reporting.builder", available: true }]);
  await page.route("**/api/v1/meta/languages", (route) =>
    json(route, {
      languages: [
        { code: "en", name: "English", english_name: "English", direction: "ltr" },
        { code: "hu", name: "magyar", english_name: "Hungarian", direction: "ltr" },
      ],
      default_language: language,
      allowed_languages: ["en", "hu"],
      current: language,
    }),
  );
  await page.route("**/api/v1/meta/strings**", (route) => json(route, { language, strings: {} }));
  await page.route("**/api/v1/resource/reporting.Dashboard/d1", (route) => {
    if (route.request().method() === "PATCH") {
      const sent = route.request().postDataJSON() as { layout: { widgets: typeof WIDGETS } };
      widgets = sent.layout.widgets;
    }
    const layout = JSON.stringify({ widgets });
    return json(route, { id: "d1", title: "Ops", version: 1, layout });
  });
  await page.route("**/api/v1/reporting/dashboards/d1/run", (route) =>
    json(route, {
      dashboard_id: "d1",
      widgets: widgets.map((widget) => ({ ...widget, result: SALES, error: null })),
    }),
  );
  await page.route("**/api/v1/resource/reporting.Report/r1", (route) =>
    json(route, { id: "r1", title: "By customer", kind: "builder" }),
  );
  await page.route("**/api/v1/reporting/run/report/r1", (route) => json(route, SALES));
  await page.goto("/login");
  await page.locator('input[type="email"]').fill("test@example.com");
  await page.locator('input[type="password"]').fill("secret");
  await page.locator('button[type="submit"]').click();
  await page.waitForURL(/\/app\//);
  await page.goto("/reporting/dashboards/d1");
}

/** How much of the page a phone doesn't show, in pixels. */
const cutOff = (page: Page): Promise<number> =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

const TEXTS = {
  en: { more: "+1 more", currency: "Currency", none: "no currency", remove: "Remove" },
  hu: { more: "+1 további", currency: "Pénznem", none: "nincs pénznem", remove: "Eltávolítás" },
};

for (const language of ["en", "hu"] as const) {
  test.describe(`a phone in ${language}`, () => {
    test.use({
      viewport: { width: 375, height: 812 },
      locale: language === "hu" ? "hu-HU" : "en-US",
    });

    test("shows each currency by itself, and a removed widget goes at once", async ({ page }) => {
      const texts = TEXTS[language];
      await openDashboard(page, language);
      const figures = page.getByRole("listitem").filter({ hasText: /12345\d+\.5 / });
      await expect(figures).toHaveText(["12345678.5 HUF", "12345679.5 EUR", "12345680.5 USD"]);
      await page.getByRole("button", { name: texts.more }).click();
      await expect(figures).toHaveCount(4);
      await expect(figures.last()).toContainText(texts.none);

      await expect(page.getByRole("img", { name: "By customer (HUF)" })).toBeVisible();
      await page.getByLabel(texts.currency, { exact: true }).selectOption("EUR");
      await expect(page.getByRole("img", { name: "By customer (EUR)" })).toBeVisible();
      expect(await cutOff(page)).toBeLessThanOrEqual(0);

      const chart = page.getByRole("toolbar", { name: "By customer" });
      await chart.getByRole("button", { name: texts.remove }).click();
      await expect(page.getByRole("img", { name: /By customer/ })).toHaveCount(0);
      await expect(page.getByRole("toolbar")).toHaveCount(1);
    });

    test("names the currency of each line of a table", async ({ page }) => {
      const texts = TEXTS[language];
      await openDashboard(page, language);
      await page.goto("/reporting/view/r1");
      const table = page.getByRole("table");
      await expect(table.getByRole("columnheader", { name: texts.currency })).toBeAttached();
      await expect(table.getByRole("row")).toHaveCount(9);
      await expect(table.getByRole("row").nth(4)).toContainText(texts.none);
      expect(await cutOff(page)).toBeLessThanOrEqual(0);
    });
  });
}
