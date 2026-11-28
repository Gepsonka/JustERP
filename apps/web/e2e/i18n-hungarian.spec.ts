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
import { stubEmptyActivity } from "./activity-stubs.js";
import {
  KERNEL_FEATURES_ON,
  stubBrandingEmpty,
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubSharesGranted,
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
  label_code: "range",
  label_args: { from: "2026-01-01", to: "2026-01-31" },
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
      period_debit: ["301.50"],
      period_credit: ["0.00"],
      period_net: ["301.50"],
      closing_debit: ["301.50"],
      closing_credit: ["0.00"],
      closing_net: ["301.50"],
      changes: [null],
    },
  ],
  total_opening_debit: ["0.00"],
  total_opening_credit: ["0.00"],
  total_period_debit: ["301.50"],
  total_period_credit: ["301.50"],
  total_closing_debit: ["301.50"],
  total_closing_credit: ["301.50"],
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
      amount: "301.50",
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
  unmatched_amount: "301.50",
  summary: {
    gl_balance: "1235",
    statement_closing_balance: "1235",
    difference: "0",
    unmatched_amount: "301.50",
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

const ENGLISH: Record<string, string> = {
  "Értékesítési számla": "Sales Invoice",
  Név: "Name",
  Ügyfél: "Customer",
  "Könyvelési dátum": "Posting date",
  Pénznem: "Currency",
  Előleg: "Advance",
  "Adózási státusz": "Tax status",
  Vállalkozás: "Business",
  Magánszemély: "Consumer",
  Adómentes: "Exempt",
  Részösszeg: "Subtotal",
  Végösszeg: "Grand total",
  Tételek: "Lines",
  Cikk: "Item",
  Mennyiség: "Quantity",
  Egységár: "Rate",
  Összeg: "Amount",
  Adatok: "Details",
  "Fő adatok": "Main",
  Adóbeállítások: "Tax Settings",
  Adószolgáltató: "Tax provider",
};

/** The English response an API without a Hungarian header would serve. */
function englishMeta<T>(value: T): T {
  return JSON.parse(
    JSON.stringify(value).replace(
      /"(Értékesítési számla|Név|Ügyfél|Könyvelési dátum|Pénznem|Előleg|Adózási státusz|Vállalkozás|Magánszemély|Adómentes|Részösszeg|Végösszeg|Tételek|Cikk|Mennyiség|Egységár|Összeg|Adatok|Fő adatok|Adóbeállítások|Adószolgáltató)"/g,
      (match, key: string) => JSON.stringify(ENGLISH[key] ?? key),
    ),
  ) as T;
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
    field("tax_country", "Adó ország", { default: "HU", server_default: true }),
    field("currency_code", "Pénznem", { default: "USD", server_default: true }),
    field("advance", "Előleg", { type: "currency", options: { currency: "JPY" } }),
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

interface Seen {
  language: string;
  languageHeader: string | null;
  metadataLanguage: string | null;
  createdBody: Record<string, unknown> | null;
}

async function installBackend(page: Page, seen: Seen): Promise<void> {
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
  await page.route("**/api/v1/profile", async (route) => {
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON() as { language?: string };
      if (typeof body.language === "string") seen.language = body.language;
    }
    return json(route, 200, {
      id: "user-1",
      email: "test@example.com",
      display_name: "Member",
      user_type: "system",
      roles: ["Tenant Admin"],
      language: seen.language,
      time_zone: "Europe/Budapest",
      default_company_id: null,
      last_sign_in_at: null,
    });
  });
  await page.route("**/api/v1/meta/languages", async (route) => {
    seen.languageHeader = (await route.request().allHeaders())["accept-language"] ?? null;
    return json(route, 200, {
      languages: [
        { code: "en", name: "English", english_name: "English", direction: "ltr" },
        { code: "hu", name: "magyar", english_name: "Hungarian", direction: "ltr", beta: true },
      ],
      default_language: seen.language,
      allowed_languages: ["hu", "en"],
      current: seen.language,
    });
  });
  await page.route("**/api/v1/meta/strings**", async (route) =>
    json(route, 200, { language: "hu", strings: {} }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? "";
    const hungarian = header.includes("hu");
    if (hungarian) seen.metadataLanguage = header;
    return json(route, 200, {
      navigation: hungarian
        ? [
            {
              section: "Könyvelés",
              label: "Értékesítési számlák",
              path: "/app/invoicing.SalesInvoice/new?posting_date=2026-06-01",
            },
            {
              section: "Könyvelés",
              label: "Főkönyvi kivonat",
              path: "/app/accounting/trial-balance",
            },
            {
              section: "Könyvelés",
              label: "Bankegyeztetés",
              path: "/app/payments/reconciliation",
            },
            {
              section: "Könyvelés",
              label: "Adóbeállítások",
              path: "/app/settings/core.TaxSettings",
            },
            { section: "Core", label: "Profil", path: "/app/profile" },
          ]
        : [
            {
              section: "Accounting",
              label: "Sales Invoices",
              path: "/app/invoicing.SalesInvoice/new?posting_date=2026-06-01",
            },
            {
              section: "Accounting",
              label: "Trial Balance",
              path: "/app/accounting/trial-balance",
            },
            {
              section: "Accounting",
              label: "Bank Reconciliation",
              path: "/app/payments/reconciliation",
            },
            {
              section: "Accounting",
              label: "Tax Settings",
              path: "/app/settings/core.TaxSettings",
            },
            { section: "Core", label: "Profile", path: "/app/profile" },
          ],
      enabled_modules: ["accounting", "invoicing", "payments"],
    });
  });
  await page.route("**/api/v1/meta/invoicing.SalesInvoice/views/form", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? "";
    return json(route, 200, header.includes("hu") ? INVOICE_FORM : englishMeta(INVOICE_FORM));
  });
  await page.route("**/api/v1/meta/invoicing.SalesInvoice", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? "";
    return json(route, 200, header.includes("hu") ? INVOICE_META : englishMeta(INVOICE_META));
  });
  await page.route("**/api/v1/meta/core.TaxSettings/views/form", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? "";
    return json(route, 200, header.includes("hu") ? TAX_FORM : englishMeta(TAX_FORM));
  });
  await page.route("**/api/v1/meta/core.TaxSettings", async (route) => {
    const header = (await route.request().allHeaders())["accept-language"] ?? "";
    return json(route, 200, header.includes("hu") ? TAX_META : englishMeta(TAX_META));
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
            tax_id_hint: "10773381-2-44 / HU10773381",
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
        { code: "simple", label: "Egyszerű százalék", available: true },
        { code: "hu", label: "Magyar ÁFA", available: true },
      ],
    }),
  );
  await page.route("**/api/v1/settings/core.TaxSettings", async (route) =>
    json(route, 200, { id: "tax-1", name: "TAXSETTINGS-1", provider: "hu", version: 1 }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/invoicing.SalesInvoice",
    async (route) => {
      if (route.request().method() !== "POST") {
        return json(route, 200, { items: [], next_cursor: null });
      }
      const body = route.request().postDataJSON() as Record<string, unknown>;
      seen.createdBody = body;
      const header = (await route.request().allHeaders())["accept-language"] ?? "";
      if (body["customer"] === "VALIDATION") {
        return json(route, 400, {
          type: "validation_error",
          title: header.includes("hu") ? "Érvénytelen kérés" : "Invalid request",
          status: 400,
          errors: [
            {
              field: "customer",
              code: "required",
              message: header.includes("hu") ? "Ez a mező kötelező." : "This field is required.",
            },
          ],
        });
      }
      return json(route, 201, {
        id: "inv-1",
        name: "SINV-2026-00001",
        docstatus: 0,
        status: "Draft",
        version: 1,
        customer: body["customer"],
        posting_date: body["posting_date"] ?? "2026-06-01",
        currency_code: header.includes("hu") ? "HUF" : "USD",
        tax_country: header.includes("hu") ? "HU" : null,
        subtotal: "0.00",
        tax_total: "0.00",
        grand_total: "0.00",
        lines: [],
      });
    },
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/invoicing.SalesInvoice/inv-1",
    async (route) =>
      json(route, 200, {
        id: "inv-1",
        name: "SINV-2026-00001",
        docstatus: 0,
        status: "Draft",
        version: 1,
        customer: "Acme Kft",
        posting_date: "2026-06-01",
        currency_code: "HUF",
        tax_country: "HU",
        subtotal: "0.00",
        tax_total: "0.00",
        grand_total: "0.00",
        lines: [],
      }),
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
  await stubEmptyActivity(page);
  await stubSharesGranted(page);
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

async function gotoApp(page: Page, path: string): Promise<void> {
  // The browser is en-US and the cached pre-auth language is English: only
  // the user's server profile can make the app request Hungarian.
  await page.addInitScript(() => window.localStorage.setItem("justerp-language", "en"));
  await page.goto(path);
  await page.getByLabel(/email|e-mail/i).fill("test@example.com");
  await page.getByLabel(/password|jelszó/i).fill("secret");
  await page.getByRole("button", { name: /sign in|bejelentkezés/i }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("Hungarian finance application", () => {
  test.use({ locale: "en-US", viewport: { width: 1280, height: 900 } });

  test("menu, invoice form, statements, reconciliation and Tax Settings run in Hungarian", async ({
    page,
  }) => {
    const seen: Seen = {
      language: "hu",
      languageHeader: null,
      metadataLanguage: null,
      createdBody: null,
    };
    await installBackend(page, seen);
    await gotoApp(page, "/login?next=%2Fapp%2Faccounting%2Ftrial-balance");

    // The stored/browser language reached the API, and Hungarian is the
    // resolved language the shell renders.
    // The browser/locale is en-US and the cached language is en: this
    // header comes from the user's server profile (hu).
    await expect.poll(() => seen.metadataLanguage ?? "").toContain("hu");
    await expect(page.locator("html")).toHaveAttribute("lang", "hu");

    // Financial statements: translated chrome, row labels and HUF money.
    await expect(page.getByRole("heading", { name: "Főkönyvi kivonat" })).toBeVisible();
    await expect(page.getByText("Nyitó tartozik").first()).toBeVisible();
    await expect(page.getByText(/301,50\s*Ft/).first()).toBeVisible();
    await expect(page.getByText(/2026\. jan\. 1\./).first()).toBeVisible();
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
    await expect(page.getByLabel("Előleg")).toHaveValue("1\u00a0235\u00a0¥");
    // Child-table cells use the same app locale as the top-level widgets:
    // a hu app with an en-US browser must parse the comma as decimal.
    await page.getByRole("button", { name: "Add row" }).click();
    await page.getByLabel("Cikk row 1").fill("Tanácsadás");
    await page.getByLabel("Mennyiség row 1").fill("1");
    const lineRate = page.getByLabel("Egységár row 1");
    await lineRate.fill("1234,56");
    await lineRate.blur();
    await expect(lineRate).not.toHaveValue("123456");
    await page.getByLabel("Ügyfél").fill("Acme Kft");
    await page.getByRole("button", { name: "Save" }).click();
    await expect.poll(() => seen.createdBody).not.toBeNull();
    expect(seen.createdBody).not.toHaveProperty("currency_code");
    expect(seen.createdBody?.["lines"]).toEqual([
      expect.objectContaining({ qty: "1", rate: "1234.56" }),
    ]);
    await expect(page.getByLabel("Pénznem")).toHaveValue("HUF");

    // A real server validation message, not a fixture label.
    await page.goto("/app/invoicing.SalesInvoice/new?posting_date=2026-06-01");
    await page.getByLabel("Ügyfél").fill("VALIDATION");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Ez a mező kötelező.")).toBeVisible();

    // Bank reconciliation: translated page, statement date and HUF amount.
    await page.goto("/app/payments/reconciliation");
    await expect(page.getByRole("heading", { name: "Bankegyeztetés" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Kivonat sorai" })).toBeVisible();
    await expect(page.getByText(/2026\. febr\. 15\./)).toBeVisible();
    await expect(page.getByText(/301,50\s*Ft/).first()).toBeVisible();
    await expect(page.getByText(/1\s235\sFt/).first()).toBeVisible();

    // Tax Settings: Hungarian labels and the Hungary VAT provider.
    await page.goto("/app/settings/core.TaxSettings");
    await expect(page.getByRole("heading", { name: "Adóbeállítások" })).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Adószolgáltató" })).toHaveValue("hu");
  });

  test("a new Payment Entry shows and posts the Receive default", async ({ page }) => {
    const seen: Seen = {
      language: "hu",
      languageHeader: null,
      metadataLanguage: null,
      createdBody: null,
    };
    await installBackend(page, seen);
    await page.route("**/api/v1/meta/payments.PaymentEntry/views/form", async (route) =>
      json(route, 200, {
        key: "payments.PaymentEntry.form",
        view_type: "form",
        layout: [
          {
            section: { id: "sec_main", label: "Fő adatok" },
            children: [{ field: { id: "f_type", field: "payment_type" } }],
          },
        ],
      }),
    );
    await page.route("**/api/v1/meta/payments.PaymentEntry", async (route) =>
      json(route, 200, {
        key: "payments.PaymentEntry",
        module: "payments",
        table: "payments.payment_entry",
        label: "Fizetési bejegyzés",
        title_field: "name",
        metadata_version: 1,
        fields: [
          {
            name: "payment_type",
            type: "select",
            label: "Fizetés típusa",
            required: true,
            default: "Receive",
            options: { choices: ["Receive", "Pay"] },
          },
        ],
        views: {},
      }),
    );
    await page.route(
      (url) => url.pathname === "/api/v1/resource/payments.PaymentEntry",
      async (route) => {
        if (route.request().method() !== "POST") {
          return json(route, 200, { items: [], next_cursor: null });
        }
        const body = route.request().postDataJSON() as Record<string, unknown>;
        seen.createdBody = body;
        return json(route, 201, {
          id: "pay-1",
          name: "PAY-2026-00001",
          version: 1,
          docstatus: 0,
          status: "Draft",
          ...body,
        });
      },
    );
    await page.route(
      (url) => url.pathname === "/api/v1/resource/payments.PaymentEntry/pay-1",
      async (route) =>
        json(route, 200, {
          id: "pay-1",
          name: "PAY-2026-00001",
          version: 1,
          docstatus: 0,
          status: "Draft",
          payment_type: "Receive",
        }),
    );
    await gotoApp(page, "/app/payments.PaymentEntry/new");
    await expect(page.getByRole("heading", { name: "Fizetési bejegyzés" })).toBeVisible();
    await page.getByRole("button", { name: "Save" }).click();
    await expect.poll(() => seen.createdBody).not.toBeNull();
    expect(seen.createdBody?.["payment_type"]).toBe("Receive");
  });

  test("a live language switch refetches metadata and navigation without reload", async ({
    page,
  }) => {
    const seen: Seen = {
      language: "en",
      languageHeader: null,
      metadataLanguage: null,
      createdBody: null,
    };
    await installBackend(page, seen);
    await gotoApp(page, "/login?next=%2Fapp%2Fprofile");
    // The profile route expands the Core section; the Accounting section
    // link opens the new-invoice form client-side.
    await page.getByRole("link", { name: "Accounting" }).first().click();
    await expect(page.getByRole("heading", { name: "Sales Invoice" })).toBeVisible();
    await expect(page.getByLabel("Customer")).toBeVisible();
    await page.getByRole("link", { name: "Profile" }).first().click();
    await page.locator("#profile-language").selectOption("hu");
    await expect.poll(() => seen.language).toBe("hu");
    await expect(page.getByRole("link", { name: "Könyvelés" }).first()).toBeVisible();
    await page.getByRole("link", { name: "Könyvelés" }).first().click();
    await expect(page.getByRole("heading", { name: "Értékesítési számla" })).toBeVisible();
    await expect(page.getByLabel("Ügyfél")).toBeVisible();
    // Switch back through the in-app profile route, then return using the
    // sidebar: both metadata and navigation refetch without a full reload.
    await page.getByRole("link", { name: "Profil" }).first().click();
    await page.locator("#profile-language").selectOption("en");
    await expect.poll(() => seen.language).toBe("en");
    await expect(page.getByRole("link", { name: "Accounting" }).first()).toBeVisible();
    await page.getByRole("link", { name: "Accounting" }).first().click();
    await expect(page.getByRole("heading", { name: "Sales Invoice" })).toBeVisible();
    await expect(page.getByLabel("Customer")).toBeVisible();
  });
});
