import type { Page, Route } from "@playwright/test";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import {
  KERNEL_FEATURES_ON,
  stubBrandingEmpty,
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubLanguagesEnglish,
  stubSharesGranted,
  stubTenantThemeDefault,
  stubThemeMode,
} from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const SALES_INVOICE = "invoicing.SalesInvoice";
const PAYMENT = "payments.PaymentEntry";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const formView = (key: string): Record<string, unknown> => ({
  key,
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", label: "Main", columns: 2 },
          children: [{ field: { id: "f_name", field: "name" } }],
        },
      ],
    },
  ],
});

function entityMeta(entity: string): Record<string, unknown> {
  return {
    key: entity,
    module: entity.split(".")[0],
    table: entity.toLowerCase(),
    label: "Document",
    submittable: true,
    title_field: "name",
    metadata_version: 1,
    fields: [
      { name: "name", type: "data", label: "Name" },
      { name: "customer", type: "data", label: "Customer" },
      { name: "currency_code", type: "data", label: "Currency" },
      { name: "outstanding_amount", type: "currency", label: "Outstanding amount" },
      { name: "status", type: "select", label: "Status", options: { choices: ["Unpaid"] } },
      { name: "payment_type", type: "select", label: "Payment type" },
      { name: "party", type: "data", label: "Party" },
      { name: "posting_date", type: "date", label: "Posting date" },
      { name: "reference", type: "data", label: "Reference" },
      { name: "amount", type: "currency", label: "Amount" },
    ],
    views: {},
  };
}

async function installShell(page: Page): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/resource/core.Company?**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [
          {
            section: "Accounting",
            label: "Bank Reconciliation",
            path: "/app/payments/reconciliation",
          },
        ],
      });
    }
    if (url.pathname.endsWith("/views/form")) {
      const key = url.pathname.split("/meta/")[1]?.replace("/views/form", "") ?? "";
      return json(route, 200, formView(`${key}.form`));
    }
    const key = url.pathname.split("/meta/")[1] ?? "";
    return json(route, 200, entityMeta(key));
  });
  await stubTenantThemeDefault(page);
  await stubThemeMode(page);
  await stubFrontendModulesEmpty(page);
  await stubLanguagesEnglish(page);
  await stubBrandingEmpty(page);
  await stubSharesGranted(page);
  await stubEmptyActivity(page);
  await stubFeatureVerdicts(page, [
    ...KERNEL_FEATURES_ON,
    { id: "payments.entries", available: true, provider: "payments" },
    { id: "payments.reconciliation", available: true, provider: "payments" },
  ]);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("payments", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  test("registers a payment from an invoice with a blank reference", async ({ page }) => {
    await installShell(page);
    await page.route("**/api/v1/resource/accounting.Account/search?**", async (route) =>
      json(route, 200, {
        items: [{ id: "acc-bank", account_code: "6700", account_name: "Main Bank" }],
      }),
    );
    await page.route("**/api/v1/resource/accounting.Account/acc-bank", async (route) =>
      json(route, 200, { id: "acc-bank", account_code: "6700", account_name: "Main Bank" }),
    );
    await page.route(`**/api/v1/resource/${SALES_INVOICE}/inv-1`, async (route) =>
      json(route, 200, {
        id: "inv-1",
        name: "SINV-2026-00001",
        docstatus: 1,
        customer: "ACME",
        currency_code: "USD",
        outstanding_amount: "100.00",
        status: "Unpaid",
        version: 3,
      }),
    );
    let registerBody: Record<string, unknown> | null = null;
    await page.route("**/api/v1/payments/invoices/**/register-payment", async (route) => {
      registerBody = route.request().postDataJSON() as Record<string, unknown>;
      await json(route, 200, {
        payment: { id: "pay-1", name: "PAY-2026-00001", version: 1 },
        invoice: { id: "inv-1", outstanding_amount: "0.00", status: "Paid" },
      });
    });
    await page.route(`**/api/v1/resource/${PAYMENT}/pay-1`, async (route) =>
      json(route, 200, {
        id: "pay-1",
        name: "PAY-2026-00001",
        docstatus: 1,
        payment_type: "Receive",
        party: "ACME",
        amount: "100.00",
        status: "Submitted",
        version: 1,
      }),
    );
    await signIn(page);
    await page.goto(`/app/${SALES_INVOICE}/inv-1`);
    await page.getByRole("button", { name: "Register payment" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.getByRole("combobox", { name: "Payment account" }).click();
    await page.getByRole("combobox", { name: "Search Payment account" }).fill("main");
    await page.getByRole("option", { name: /Main Bank/ }).click();
    await page.getByRole("button", { name: "Record payment" }).click();
    await page.waitForURL(new RegExp(`/app/${PAYMENT}/pay-1$`));
    await expect(page.getByRole("heading", { name: "PAY-2026-00001" })).toBeVisible();
    expect(registerBody).not.toBeNull();
    expect(registerBody).not.toHaveProperty("reference");
  });

  test("reconciles a statement line against a suggested payment", async ({ page }) => {
    await installShell(page);
    await page.route("**/api/v1/resource/payments.BankAccount?**", async (route) =>
      json(route, 200, {
        items: [
          {
            id: "bank-1",
            name: "BANK-00001",
            bank_name: "Main Bank",
            account_number: "123",
            iban: null,
            account: "acc-bank",
            currency_code: "USD",
            active: true,
          },
        ],
      }),
    );
    const payment = {
      id: "pay-1",
      name: "PAY-2026-00001",
      payment_type: "Receive",
      party: "ACME",
      posting_date: "2026-02-15",
      amount: "50.00",
      currency_code: "USD",
      reference: "TRX-1",
      bank_account: "bank-1",
      payment_account: "acc-bank",
    };
    const line = {
      id: "line-1",
      name: "BSL-00001",
      statement: "stmt-1",
      bank_account: "bank-1",
      line_date: "2026-02-15",
      description: "ACME transfer",
      amount: "50.00",
      currency_code: "USD",
      reference: "TRX-1",
      status: "Unmatched",
      payment_entry: null,
      payment_name: null,
      matched_amount: "0",
      version: 1,
      suggestions: [{ payment_entry: payment, score: 100, remaining_amount: "50.00" }],
    };
    let matched = false;
    await page.route("**/api/v1/payments/reconciliation?**", async (route) =>
      json(route, 200, {
        bank_account: {
          id: "bank-1",
          name: "BANK-00001",
          bank_name: "Main Bank",
          account_number: "123",
          iban: null,
          account: "acc-bank",
          currency_code: "USD",
          active: true,
        },
        statement: {
          id: "stmt-1",
          name: "BST-2026-00001",
          bank_account: "bank-1",
          statement_date: "2026-02-28",
          opening_balance: "0",
          closing_balance: "50.00",
          currency_code: "USD",
          source_file_name: "statement.csv",
        },
        lines: [
          {
            ...line,
            status: matched ? "Matched" : "Unmatched",
            payment_entry: matched ? "pay-1" : null,
            payment_name: matched ? "PAY-2026-00001" : null,
            matched_amount: matched ? "50.00" : "0",
            suggestions: matched ? [] : line.suggestions,
          },
        ],
        payments: [payment],
        matched_totals: matched ? { "pay-1": "50.00" } : {},
        unmatched_amount: matched ? "0" : "50.00",
        summary: {
          gl_balance: "50.00",
          statement_closing_balance: "50.00",
          difference: "0.00",
          unmatched_amount: matched ? "0" : "50.00",
          currency_code: "USD",
          places: 2,
          as_of: "2026-02-28",
          gl_available: true,
          unavailable_reason: null,
        },
      }),
    );
    await page.route("**/api/v1/payments/statement-lines/line-1/match", async (route) => {
      matched = true;
      await json(route, 200, { line: { ...line, status: "Matched", payment_entry: "pay-1" } });
    });
    await signIn(page);
    await page.goto("/app/payments/reconciliation");
    await expect(page.getByRole("option", { name: /ACME transfer/ })).toBeVisible();
    await page.getByRole("button", { name: "Match" }).click();
    await expect(page.getByText("Matched", { exact: true })).toBeVisible();
  });

  test("imports a statement with the opening balance left blank, and replaces it", async ({
    page,
  }) => {
    await installShell(page);
    const imports: Record<string, unknown>[] = [];
    const answer = { line_count: 1, lines_with_payment: 0, read_as: [] };
    await page.route("**/api/v1/resource/payments.BankAccount?**", async (route) =>
      json(route, 200, {
        items: [
          {
            id: "bank-1",
            name: "BANK-00001",
            bank_name: "Main Bank",
            account_number: "123",
            iban: null,
            account: "acc-bank",
            currency_code: "USD",
            active: true,
          },
        ],
      }),
    );
    await page.route("**/api/v1/payments/reconciliation?**", async (route) =>
      json(route, 200, {
        bank_account: {
          id: "bank-1",
          name: "BANK-00001",
          bank_name: "Main Bank",
          account_number: "123",
          iban: null,
          account: "acc-bank",
          currency_code: "USD",
          active: true,
        },
        statement: null,
        lines: [],
        payments: [],
        matched_totals: {},
        unmatched_amount: "0",
        summary: {
          gl_balance: null,
          statement_closing_balance: "0.00",
          difference: null,
          unmatched_amount: "0",
          currency_code: "USD",
          places: 2,
          as_of: null,
          gl_available: false,
          unavailable_reason: "accounting.posting is unavailable",
        },
      }),
    );
    await page.route("**/api/v1/meta/payments.BankStatement", async (route) =>
      json(route, 200, { caller_rights: { create: true, delete: true } }),
    );
    await page.route("**/api/v1/payments/statements/import", async (route) => {
      const sent = route.request().postDataJSON() as Record<string, unknown>;
      imports.push(sent);
      const statement = { id: "stmt-1", name: "BST-1", currency_code: "USD" };
      // The file was imported before, so it is only stored when it replaces that one.
      await json(route, 200, { ...answer, statement, created: sent.replaces === "stmt-1" });
    });
    await signIn(page);
    await page.goto("/app/payments/reconciliation");
    await page.getByRole("button", { name: "Import CSV" }).click();
    await page.getByLabel("CSV file").setInputFiles({
      name: "statement.csv",
      mimeType: "text/csv",
      buffer: Buffer.from("Date,Description,Amount,Reference\n2026-02-15,One,10.00,REF\n"),
    });
    await page.getByLabel("Statement date").fill("2026-02-28");
    await page.getByRole("button", { name: "Import" }).click();
    await expect(page.getByText(/This file was imported before as BST-1/)).toBeVisible();
    expect(imports[0]).toMatchObject({ opening_balance: "0" });
    // Not what is usual in the person's language: the server asks if the file leaves it open.
    expect(imports[0]).not.toHaveProperty("date_order");
    expect(imports[0]).not.toHaveProperty("decimal_sign");
    expect(imports[0]).not.toHaveProperty("replaces");

    await page.getByRole("button", { name: "Replace statement" }).click();
    const question = page.getByRole("alertdialog", { name: "Replace BST-1?" });
    await expect(question).toContainText("The statement is deleted with its line");
    expect(imports).toHaveLength(1);
    await question.getByRole("button", { name: "Replace statement" }).click();
    await expect(page.getByText("Imported 1 statement line.")).toBeVisible();
    await expect(question).toBeHidden();
    expect(imports[1]).toEqual({ ...imports[0], replaces: "stmt-1" });
  });
});
