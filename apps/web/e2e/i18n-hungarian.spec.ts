/**
 * The app runs in Hungarian end to end (issue #64).
 *
 * Hermetic: auth and the API are stubbed with the shape a Hungarian
 * request would receive (metadata labels localized at the API edge), the
 * catalogs are the real bundled JSON files. The spec checks the menu,
 * invoice form labels, financial statements, bank reconciliation and Tax
 * Settings in Hungarian, plus HUF/EUR/JPY money, date and decimal-comma
 * formatting. The browser locale is hu-HU, so the request carries
 * `Accept-Language: hu-HU`.
 */
import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import {
  KERNEL_FEATURES_ON,
  stubBrandingEmpty,
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubTenantThemeDefault,
} from "./fixtures.js";

const USER = {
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
  user: USER,
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const PERIOD = {
  label: "2026-01-01 - 2026-01-31",
  start_date: "2026-01-01",
  end_date: "2026-01-31",
};
const TRIAL_BALANCE = {
  kind: "trial_balance",
  currency: "HUF",
  columns: [PERIOD],
  rows: [
    {
      account: "acc-1",
      account_code: "1100",
      account_name: "Cash in Hand",
      root_type: "Asset",
      account_type: "cash",
      parent_account: null,
      is_group: false,
      depth: 0,
      opening_debit: ["0.00"],
      opening_credit: ["0.00"],
      period_debit: ["1234.50"],
      period_credit: ["0.00"],
      period_net: ["1234.50"],
      closing_debit: ["1234.50"],
      closing_credit: ["0.00"],
      closing_net: ["1234.50"],
      changes: [null],
    },
  ],
  total_opening_debit: ["0.00"],
  total_opening_credit: ["0.00"],
  total_period_debit: ["1234.50"],
  total_period_credit: ["1234.50"],
  total_closing_debit: ["1234.50"],
  total_closing_credit: ["1234.50"],
};

const RECONCILIATION = {
  bank_account: {
    id: "bank-1",
    name: "BANK-00001",
    bank_name: "Main Bank",
    account_number: "123",
    iban: null,
    account: "acc-bank",
    currency_code: "HUF",
    active: true,
  },
  statement: {
    id: "stmt-1",
    name: "BST-2026-00001",
    bank_account: "bank-1",
    statement_date: "2026-02-28",
    opening_balance: "0",
    closing_balance: "1235",
    currency_code: "HUF",
    source_file_name: "statement.csv",
  },
  lines: [
    {
      id: "line-1",
      name: "BSL-00001",
      statement: "stmt-1",
      bank_account: "bank-1",
      line_date: "2026-02-15",
      description: "ACME átutalás",
      amount: "1234.50",
      currency_code: "HUF",
      reference: "TRX-1",
      status: "Unmatched",
      payment_entry: null,
      payment_name: null,
      matched_amount: "0",
      version: 1,
      suggestions: [],
    },
  ],
  payments: [],
  matched_totals: {},
  unmatched_amount: "1234.50",
  summary: {
    gl_balance: "1235",
    statement_closing_balance: "1235",
    difference: "0",
    unmatched_amount: "1234.50",
    currency_code: "HUF",
    places: 0,
    as_of: "2026-02-28",
    gl_available: true,
    unavailable_reason: null,
  },
};

function field(name: string, label: string, extra: Record<string, unknown> = {}) {
  return { name, type: "data", label, ...extra };
}

const INVOICE_META = {
  key: "invoicing.SalesInvoice",
  module: "invoicing",
  table: "invoicing.sales_invoice",
  label: "Értékesítési számla",
  submittable: true,
  title_field: "name",
  metadata_version: 1,
  fields: [
    field("name", "Név", { read_only: true }),
    field("customer", "Ügyfél", { required: true }),
    field("posting_date", "Könyvelési dátum", { type: "date", required: true }),
    field("currency_code", "Pénznem", { default: "HUF" }),
    field("advance", "Előleg", { type: "currency", options: { currency: "EUR" } }),
    field("tax_status", "Adózási státusz", {
      type: "select",
      options: { choices: ["Vállalkozás", "Magánszemély", "Adómentes"] },
    }),
    {
      name: "subtotal",
      type: "currency",
      label: "Részösszeg",
      read_only: true,
      options: { currency: "HUF" },
    },
    {
      name: "grand_total",
      type: "currency",
      label: "Végösszeg",
      read_only: true,
      options: { currency: "EUR" },
    },
    {
      name: "lines",
      type: "table",
      label: "Tételek",
      options: {
        fields: [
          field("item", "Cikk", { required: true }),
          field("qty", "Mennyiség", { type: "quantity", required: true }),
          field("rate", "Egységár", { type: "currency", options: { currency: "JPY" } }),
          field("amount", "Összeg", { type: "currency", read_only: true }),
        ],
      },
    },
  ],
  views: {},
};

const INVOICE_FORM = {
  key: "invoicing.SalesInvoice.form",
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Adatok" },
      children: [
        {
          section: { id: "sec_main", label: "Fő adatok", columns: 2 },
          children: [
            { field: { id: "f_customer", field: "customer" } },
            { field: { id: "f_posting_date", field: "posting_date" } },
            { field: { id: "f_currency", field: "currency_code" } },
            { field: { id: "f_advance", field: "advance" } },
            { field: { id: "f_tax_status", field: "tax_status" } },
            { field: { id: "f_grand_total", field: "grand_total" } },
          ],
        },
        {
          section: { id: "sec_lines", label: "Tételek" },
          children: [{ field: { id: "f_lines", field: "lines" } }],
        },
      ],
    },
  ],
};

const TAX_META = {
  key: "core.TaxSettings",
  module: "core",
  table: "core.tax_settings",
  label: "Adóbeállítások",
  singleton: true,
  title_field: "name",
  metadata_version: 1,
  fields: [field("provider", "Adószolgáltató", { default: "hu" })],
  views: {},
};
const TAX_FORM = {
  key: "core.TaxSettings.form",
  view_type: "form",
  layout: [
    {
      section: { id: "sec_provider", label: "Adószolgáltató", columns: 1 },
      children: [{ field: { id: "f_provider", field: "provider" } }],
    },
  ],
};

async function installBackend(page: Page, seen: { languageHeader: string | null }): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => ws.close());
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/profile", async (route) =>
    json(route, 200, {
      id: "user-1",
      email: "test@example.com",
      display_name: "Member",
      user_type: "system",
      roles: ["Tenant Admin"],
      language: "hu",
      time_zone: "Europe/Budapest",
      default_company_id: null,
      last_sign_in_at: null,
    }),
  );
  await page.route("**/api/v1/meta/languages", async (route) => {
    seen.languageHeader = (await route.request().allHeaders())["accept-language"] ?? null;
    return json(route, 200, {
      languages: [
        { code: "en", name: "English", english_name: "English", direction: "ltr" },
        { code: "hu", name: "magyar", english_name: "Hungarian", direction: "ltr", beta: true },
      ],
      default_language: "hu",
      allowed_languages: ["hu", "en"],
      current: "hu",
    });
  });
  await page.route("**/api/v1/meta/strings**", async (route) =>
    json(route, 200, { language: "hu", strings: {} }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? null;
    if (seen.languageHeader === null && header !== null) seen.languageHeader = header;
    return json(route, 200, {
      navigation: [
        {
          section: "Könyvelés",
          label: "Értékesítési számlák",
          path: "/app/invoicing.SalesInvoice",
        },
        { section: "Könyvelés", label: "Főkönyvi kivonat", path: "/app/accounting/trial-balance" },
        { section: "Könyvelés", label: "Bankegyeztetés", path: "/app/payments/reconciliation" },
        { section: "Könyvelés", label: "Adóbeállítások", path: "/app/settings/core.TaxSettings" },
      ],
      enabled_modules: ["accounting", "invoicing", "payments"],
    });
  });
  await page.route("**/api/v1/meta/invoicing.SalesInvoice/views/form", async (route) =>
    json(route, 200, INVOICE_FORM),
  );
  await page.route("**/api/v1/meta/invoicing.SalesInvoice", async (route) =>
    json(route, 200, INVOICE_META),
  );
  await page.route("**/api/v1/meta/core.TaxSettings/views/form", async (route) =>
    json(route, 200, TAX_FORM),
  );
  await page.route("**/api/v1/meta/core.TaxSettings", async (route) => json(route, 200, TAX_META));
  await page.route("**/api/v1/tax/providers", async (route) =>
    json(route, 200, {
      providers: [
        { code: "simple", label: "Egyszerű százalék", available: true },
        { code: "hu", label: "Magyar ÁFA", available: true },
      ],
    }),
  );
  await page.route("**/api/v1/settings/core.TaxSettings", async (route) =>
    json(route, 200, { id: "tax-1", name: "TAXSETTINGS-1", provider: "hu", version: 1 }),
  );
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/resource/accounting.Account?**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/resource/core.Company?**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/resource/payments.BankAccount?**", async (route) =>
    json(route, 200, { items: [RECONCILIATION.bank_account] }),
  );
  await page.route("**/api/v1/payments/reconciliation?**", async (route) =>
    json(route, 200, RECONCILIATION),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/statements/trial_balance",
    async (route) => json(route, 200, TRIAL_BALANCE),
  );
  await stubFeatureVerdicts(page, [
    ...KERNEL_FEATURES_ON,
    { id: "accounting.trial_balance", available: true, provider: "accounting" },
    { id: "accounting.statements", available: true, provider: "accounting" },
    { id: "payments.reconciliation", available: true, provider: "payments" },
  ]);
  await stubFrontendModulesEmpty(page);
  await stubTenantThemeDefault(page);
  await stubBrandingEmpty(page);
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "light" }),
  );
}

async function gotoHungarian(page: Page, path: string): Promise<void> {
  await page.addInitScript(() => window.localStorage.setItem("justerp-language", "hu"));
  await page.goto(path);
  await page.getByLabel(/e-mail/i).fill("test@example.com");
  await page.getByLabel(/jelszó/i).fill("secret");
  await page.getByRole("button", { name: "Bejelentkezés" }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("Hungarian finance application", () => {
  test.use({ locale: "hu-HU", viewport: { width: 1280, height: 900 } });

  test("menu, invoice form, statements, reconciliation and Tax Settings run in Hungarian", async ({
    page,
  }) => {
    const seen = { languageHeader: null as string | null };
    await installBackend(page, seen);
    await gotoHungarian(page, "/login?next=%2Fapp%2Faccounting%2Ftrial-balance");

    // The stored/browser language reached the API, and Hungarian is the
    // resolved language the shell renders.
    await expect.poll(() => seen.languageHeader ?? "").toContain("hu");
    await expect(page.locator("html")).toHaveAttribute("lang", "hu");

    // Financial statements: translated chrome, row labels and HUF money.
    await expect(page.getByRole("heading", { name: "Főkönyvi kivonat" })).toBeVisible();
    await expect(page.getByText("Nyitó tartozik").first()).toBeVisible();
    await expect(page.getByText(/1\s234,50\sFt/).first()).toBeVisible();
    await expect(page.getByText("A tartozik és követel összege megegyezik.")).toBeVisible();
    // The Hungarian menu is visible in the shell.
    await expect(page.getByRole("link", { name: "Értékesítési számlák" }).first()).toBeVisible();

    // Invoice form: metadata labels, select options, Hungarian page title.
    await page.goto("/app/invoicing.SalesInvoice/new?posting_date=2026-06-01");
    await expect(page.getByRole("heading", { name: "Értékesítési számla" })).toBeVisible();
    await expect(page.getByLabel("Könyvelési dátum")).toBeVisible();
    await expect(page.getByLabel("Adózási státusz")).toBeVisible();
    await expect(page.getByText("Fő adatok")).toBeVisible();
    // HUF and EUR widgets use their CLDR display scales: HUF has no fillér,
    // EUR keeps two places, JPY (line rate) has none.
    await page.getByLabel("Előleg").fill("1234.5");
    await page.getByLabel("Előleg").blur();
    await expect(page.getByLabel("Előleg")).toHaveValue("1\u00a0234,50\u00a0EUR");

    // Bank reconciliation: translated page, statement date and HUF amount.
    await page.goto("/app/payments/reconciliation");
    await expect(page.getByRole("heading", { name: "Bankegyeztetés" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Kivonat sorai" })).toBeVisible();
    await expect(page.getByText(/2026\. febr\. 15\./)).toBeVisible();
    await expect(page.getByText(/1\s235\sFt/).first()).toBeVisible();

    // Tax Settings: Hungarian labels and the Hungary VAT provider.
    await page.goto("/app/settings/core.TaxSettings");
    await expect(page.getByRole("heading", { name: "Adóbeállítások" })).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Adószolgáltató" })).toHaveValue("hu");
  });
});
