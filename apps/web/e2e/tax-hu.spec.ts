import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubShellBoot, stubThemeMode } from "./fixtures.js";

const ENTITY = "invoicing.SalesInvoice";
const INVOICE_ID = "inv-hu-1";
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

const LINE_COLUMNS = [
  { name: "item", type: "data", label: "Item", required: true },
  { name: "qty", type: "quantity", label: "Qty", required: true },
  { name: "rate", type: "currency", label: "Rate" },
  { name: "tax_category", type: "data", label: "Tax category" },
  { name: "tax_rate", type: "percent", label: "Tax rate %" },
  { name: "amount", type: "currency", label: "Amount", read_only: true },
];

const TAX_COLUMNS = [
  { name: "tax_code", type: "data", label: "Tax code", read_only: true },
  { name: "rate", type: "percent", label: "Rate %", read_only: true },
  { name: "taxable_base", type: "currency", label: "Taxable base", read_only: true },
  { name: "tax_amount", type: "currency", label: "Tax amount", read_only: true },
  { name: "exemption_reason", type: "data", label: "Exemption reason", read_only: true },
];

const META = {
  key: ENTITY,
  module: "invoicing",
  table: "invoicing.sales_invoice",
  label: "Sales Invoice",
  submittable: true,
  title_field: "name",
  metadata_version: 1,
  fields: [
    { name: "name", type: "data", label: "Name", read_only: true },
    { name: "customer", type: "data", label: "Customer", required: true },
    { name: "posting_date", type: "date", label: "Posting date", required: true },
    { name: "currency_code", type: "data", label: "Currency", default: "HUF" },
    { name: "party_country", type: "data", label: "Party country" },
    { name: "tax_country", type: "data", label: "Tax country" },
    { name: "tax_number", type: "data", label: "Tax number" },
    {
      name: "tax_status",
      type: "select",
      label: "Tax status",
      options: { choices: ["Business", "Consumer", "Exempt"] },
      default: "Business",
    },
    {
      name: "lines",
      type: "table",
      label: "Lines",
      options: { fields: LINE_COLUMNS },
    },
    {
      name: "tax_breakdown",
      type: "table",
      label: "Tax breakdown",
      read_only: true,
      options: { fields: TAX_COLUMNS },
    },
    { name: "subtotal", type: "currency", label: "Subtotal", read_only: true },
    { name: "tax_total", type: "currency", label: "Tax total", read_only: true },
    { name: "grand_total", type: "currency", label: "Grand total", read_only: true },
  ],
  views: {},
};

const FORM = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", label: "Main", columns: 2 },
          children: [
            { field: { id: "f_customer", field: "customer" } },
            { field: { id: "f_posting_date", field: "posting_date" } },
            { field: { id: "f_currency_code", field: "currency_code" } },
            { field: { id: "f_party_country", field: "party_country" } },
            { field: { id: "f_tax_country", field: "tax_country" } },
            { field: { id: "f_tax_number", field: "tax_number" } },
            { field: { id: "f_tax_status", field: "tax_status" } },
          ],
        },
        {
          section: { id: "sec_lines", label: "Lines" },
          children: [{ field: { id: "f_lines", field: "lines" } }],
        },
        {
          section: { id: "sec_tax", label: "Tax breakdown" },
          children: [{ field: { id: "f_tax_breakdown", field: "tax_breakdown" } }],
        },
        {
          section: { id: "sec_totals", label: "Totals" },
          children: [
            { field: { id: "f_subtotal", field: "subtotal" } },
            { field: { id: "f_tax_total", field: "tax_total" } },
            { field: { id: "f_grand_total", field: "grand_total" } },
          ],
        },
      ],
    },
  ],
};

const SETTINGS_ENTITY = "core.TaxSettings";
const SETTINGS_META = {
  key: SETTINGS_ENTITY,
  module: "core",
  table: "core.tax_settings",
  label: "Tax Settings",
  singleton: true,
  title_field: "name",
  metadata_version: 1,
  fields: [{ name: "provider", type: "data", label: "Tax provider", default: "simple" }],
  views: {},
};
const SETTINGS_FORM = {
  key: `${SETTINGS_ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_provider", columns: 1 },
      children: [{ field: { id: "f_provider", field: "provider" } }],
    },
  ],
};

const TAX_ROWS = [
  {
    id: "tax-1",
    tax_code: "HU-27",
    tax_category: "standard",
    rate: "27.00",
    taxable_base: "1000.00",
    tax_amount: "270.00",
    reverse_charge: false,
    exemption_reason: null,
  },
];

const CREATED = {
  id: INVOICE_ID,
  name: "SINV-2026-00001",
  docstatus: 0,
  status: "Draft",
  version: 1,
  customer: "Acme Kft",
  posting_date: "2026-06-01",
  currency_code: "HUF",
  party_country: "HU",
  tax_country: "HU",
  tax_number: "12345678-2-42",
  tax_status: "Business",
  subtotal: "1000.00",
  tax_total: "270.00",
  grand_total: "1270.00",
  lines: [
    {
      id: "line-1",
      item: "Consulting",
      qty: "1",
      rate: "1000",
      amount: "1000.00",
      tax_category: "standard",
    },
  ],
  tax_breakdown: TAX_ROWS,
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function installBackend(
  page: Page,
  posts: Record<string, unknown>[],
  settingsPatches: Record<string, unknown>[] = [],
): Promise<void> {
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
        navigation: [{ section: "Accounting", label: "Sales Invoices", path: `/app/${ENTITY}` }],
      });
    }
    if (url.pathname.endsWith(`/meta/${SETTINGS_ENTITY}/views/form`)) {
      return json(route, 200, SETTINGS_FORM);
    }
    if (url.pathname.endsWith(`/meta/${SETTINGS_ENTITY}`)) {
      return json(route, 200, SETTINGS_META);
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, FORM);
    if (url.pathname.endsWith(`/meta/${ENTITY}`)) return json(route, 200, META);
    return json(route, 404, { title: "not found" });
  });
  await page.route("**/api/v1/settings/core.TaxSettings", async (route) => {
    if (route.request().method() === "PATCH") {
      settingsPatches.push(route.request().postDataJSON() as Record<string, unknown>);
      return json(route, 200, {
        id: "tax-settings-1",
        name: "TAXSETTINGS-1",
        provider: "hu",
        version: 2,
      });
    }
    return json(route, 200, {
      id: "tax-settings-1",
      name: "TAXSETTINGS-1",
      provider: "simple",
      version: 1,
    });
  });
  await page.route("**/api/v1/countries", async (route) =>
    json(route, 200, {
      countries: [
        {
          available: true,
          defaults: {
            code: "HU",
            name: "Hungary",
            language: "hu",
            locale: "hu-HU",
            currency: "HUF",
            tax_id_label: "Adószám",
            tax_id_hint: "10773381-2-44 or HU10773381",
            default_tax_provider: "hu",
          },
        },
      ],
      selected: "HU",
      selected_pack: null,
    }),
  );
  await page.route("**/api/v1/tax/providers", async (route) =>
    json(route, 200, {
      providers: [
        { code: "simple", label: "Simple percentage", available: true },
        { code: "hu", label: "Hungary VAT (ÁFA)", available: true },
      ],
    }),
  );
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (method === "POST") {
      posts.push(route.request().postDataJSON() as Record<string, unknown>);
      return json(route, 201, CREATED);
    }
    if (method === "GET" && url.pathname.endsWith(`/${INVOICE_ID}`)) {
      return json(route, 200, CREATED);
    }
    if (method === "GET") return json(route, 200, { items: [], next_cursor: null });
    return json(route, 405, { title: "method" });
  });
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page);
}

test.describe("Hungary VAT on a sales invoice", () => {
  test("creates an invoice with a HU category and shows the tax breakdown", async ({ page }) => {
    const posts: Record<string, unknown>[] = [];
    await installBackend(page, posts);
    await page.goto(`/login?next=%2Fapp%2F${ENTITY}%2Fnew%3Fposting_date%3D2026-06-01`);
    await page.getByLabel(/email/i).fill("test@example.com");
    await page.getByLabel(/password/i).fill("secret");
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.waitForURL(/\/app\//);

    await expect(page.getByRole("heading", { name: "Sales Invoice" })).toBeVisible();
    await page.getByLabel(/^customer/i).fill("Acme Kft");
    await page.getByLabel(/^party country/i).fill("HU");
    await page.getByLabel(/^tax country/i).fill("HU");
    await page.getByLabel(/^(tax number|adószám)/i).fill("12345678-2-42");

    await page.getByRole("button", { name: "Add row" }).click();
    await page.getByLabel("Item row 1").fill("Consulting");
    await page.getByLabel("Qty row 1").fill("1");
    await page.getByLabel("Rate row 1").fill("1000");
    await page.getByLabel("Tax category row 1").fill("standard");

    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();

    expect(posts).toHaveLength(1);
    const body = posts[0] as Record<string, unknown>;
    expect(body["customer"]).toBe("Acme Kft");
    expect(body["party_country"]).toBe("HU");
    expect(body["tax_number"]).toBe("12345678-2-42");
    // Metadata default "Business" is applied by the server, not by the
    // form: untouched defaults stay off the wire (issue #64).
    expect(body["tax_status"]).toBeUndefined();
    const lines = body["lines"] as Record<string, unknown>[];
    expect(lines).toHaveLength(1);
    expect(lines[0]?.["tax_category"]).toBe("standard");
    // An empty override is omitted instead of sent as null: the server uses
    // the country pack's rate for the category.
    expect(lines[0]?.["tax_rate"]).toBeUndefined();
    expect(body["tax_breakdown"]).toBeUndefined();

    const breakdown = page.getByRole("table", { name: "Tax breakdown" });
    await expect(breakdown).toContainText("HU-27");
    await expect(breakdown).toContainText("270.00");
    await expect(page.getByLabel(/tax total/i)).toHaveValue(/HUF\s*270/);
  });
});

test.describe("Tax provider settings", () => {
  test("selects the Hungary pack from the kernel provider catalog", async ({ page }) => {
    const patches: Record<string, unknown>[] = [];
    await installBackend(page, [], patches);
    await page.goto(`/login?next=%2Fapp%2Fsettings%2F${SETTINGS_ENTITY}`);
    await page.getByLabel(/email/i).fill("test@example.com");
    await page.getByLabel(/password/i).fill("secret");
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.waitForURL(/\/app\//);

    await expect(page.getByRole("heading", { name: "Tax Settings" })).toBeVisible();
    const trigger = page.getByRole("combobox", { name: "Tax provider" });
    await expect(trigger).toContainText("Simple percentage");
    await trigger.click();
    await page.getByRole("option", { name: "Hungary VAT (ÁFA)" }).click();
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    expect(patches).toHaveLength(1);
    expect(patches[0]?.["provider"]).toBe("hu");
  });
});
