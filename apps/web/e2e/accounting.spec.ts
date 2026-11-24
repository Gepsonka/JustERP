import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubFeatureVerdicts } from "./fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";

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

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const ACCOUNTS = [
  {
    id: "11111111-1111-1111-1111-111111111111",
    name: "ACC-00001",
    account_code: "1000",
    account_name: "Assets",
    root_type: "Asset",
    account_type: "none",
    parent_account: null,
    is_group: true,
    currency: null,
    disabled: false,
  },
  {
    id: "22222222-2222-2222-2222-222222222222",
    name: "ACC-00002",
    account_code: "1100",
    account_name: "Cash in Hand",
    root_type: "Asset",
    account_type: "cash",
    parent_account: "11111111-1111-1111-1111-111111111111",
    is_group: false,
    currency: null,
    disabled: false,
  },
];

const PERIOD = {
  label: "2026-01-01 - 2026-01-31",
  start_date: "2026-01-01",
  end_date: "2026-01-31",
};

const TB_ROW = {
  account: "22222222-2222-2222-2222-222222222222",
  account_code: "1100",
  account_name: "Cash in Hand",
  root_type: "Asset",
  account_type: "cash",
  parent_account: "11111111-1111-1111-1111-111111111111",
  is_group: false,
  depth: 1,
  opening_debit: ["0.00"],
  opening_credit: ["0.00"],
  period_debit: ["100.00"],
  period_credit: ["0.00"],
  period_net: ["100.00"],
  closing_debit: ["100.00"],
  closing_credit: ["0.00"],
  closing_net: ["100.00"],
  changes: [null],
};

const TRIAL_BALANCE = {
  kind: "trial_balance",
  currency: "USD",
  columns: [PERIOD],
  rows: [
    {
      ...TB_ROW,
      account: "11111111-1111-1111-1111-111111111111",
      account_code: "1000",
      account_name: "Assets",
      account_type: "none",
      parent_account: null,
      is_group: true,
      depth: 0,
    },
    TB_ROW,
    {
      ...TB_ROW,
      account: "33333333-3333-3333-3333-333333333333",
      account_code: "4000",
      account_name: "Sales",
      root_type: "Income",
      account_type: "none",
      parent_account: null,
      depth: 0,
      opening_debit: ["0.00"],
      opening_credit: ["0.00"],
      period_debit: ["0.00"],
      period_credit: ["100.00"],
      period_net: ["-100.00"],
      closing_debit: ["0.00"],
      closing_credit: ["100.00"],
      closing_net: ["-100.00"],
    },
  ],
  total_opening_debit: ["0.00"],
  total_opening_credit: ["0.00"],
  total_period_debit: ["100.00"],
  total_period_credit: ["100.00"],
  total_closing_debit: ["100.00"],
  total_closing_credit: ["100.00"],
};

const PROFIT_LOSS = {
  kind: "profit_loss",
  currency: "USD",
  columns: [PERIOD],
  rows: [
    {
      account: "44444444-4444-4444-4444-444444444444",
      account_code: "4100",
      account_name: "Sales",
      root_type: "Income",
      account_type: "none",
      parent_account: null,
      is_group: false,
      depth: 0,
      amounts: ["70.00"],
      changes: [null],
    },
    {
      account: "55555555-5555-5555-5555-555555555555",
      account_code: "5100",
      account_name: "Office",
      root_type: "Expense",
      account_type: "none",
      parent_account: null,
      is_group: false,
      depth: 0,
      amounts: ["20.00"],
      changes: [null],
    },
  ],
  income_total: ["70.00"],
  expense_total: ["20.00"],
  net_profit: ["50.00"],
  net_profit_changes: [null],
};

const BALANCE_SHEET = {
  kind: "balance_sheet",
  currency: "USD",
  columns: [
    { label: "As of 2026-01-31", start_date: null, end_date: "2026-01-31" },
    { label: "As of 2026-02-28", start_date: null, end_date: "2026-02-28" },
  ],
  rows: [
    {
      account: "11111111-1111-1111-1111-111111111111",
      account_code: "1000",
      account_name: "Assets",
      root_type: "Asset",
      account_type: "none",
      parent_account: null,
      is_group: true,
      depth: 0,
      amounts: ["100.00", "120.00"],
      changes: [null, { absolute: "20.00", percent: "20.00" }],
      synthetic: null,
    },
    {
      ...TB_ROW,
      amounts: ["100.00", "120.00"],
      changes: [null, { absolute: "20.00", percent: "20.00" }],
      synthetic: null,
    },
    {
      account: null,
      account_code: null,
      account_name: "Current year earnings",
      root_type: "Equity",
      account_type: "none",
      parent_account: null,
      is_group: false,
      depth: 0,
      amounts: ["0.00", "20.00"],
      changes: [null, { absolute: "20.00", percent: null }],
      synthetic: "current_earnings",
    },
  ],
  total_assets: ["100.00", "120.00"],
  total_liabilities: ["0.00", "0.00"],
  total_equity: ["100.00", "120.00"],
  current_earnings: ["0.00", "20.00"],
  prior_unclosed_earnings: ["0.00", "0.00"],
  difference: ["0.00", "0.00"],
  balanced: true,
};

const DRILL_DOWN = {
  account: "22222222-2222-2222-2222-222222222222",
  account_code: "1100",
  account_name: "Cash in Hand",
  root_type: "Asset",
  is_group: false,
  from_date: "2026-01-01",
  to_date: "2026-01-31",
  total: 1,
  offset: 0,
  limit: 25,
  total_debit: "100.00",
  total_credit: "0.00",
  net: "100.00",
  statement_amount: "100.00",
  exclude_closing: false,
  items: [
    {
      id: "entry-1",
      posting_date: "2026-01-10",
      account: "22222222-2222-2222-2222-222222222222",
      account_code: "1100",
      account_name: "Cash in Hand",
      root_type: "Asset",
      debit: "100.00",
      credit: "0.00",
      transaction_currency: null,
      transaction_amount: null,
      exchange_rate: null,
      party_type: null,
      party: null,
      remarks: null,
      is_reversal: false,
      voucher: { entity: "accounting.JournalEntry", id: "entry-1", name: "JV-2026-00001" },
    },
  ],
};

/** Stubbed shell + accounting backend (issue #59): every request stubbed. */
async function installBackend(page: Page): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, {
      user_id: "user-1",
      tenant_id: "tenant-1",
      roles: ["Tenant Admin"],
    }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/theme**", async (route) => {
    if (route.request().method() === "GET") {
      return json(route, 200, { mode: "light" });
    }
    return route.fallback();
  });
  await page.route("**/api/v1/meta/theme/mode**", async (route) =>
    json(route, 200, { mode: "light" }),
  );
  // Generic fallback first: later registrations win, so specific routes below win.
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return route.fallback();
    }
    return json(route, 200, {});
  });
  await stubEmptyActivity(page);
  // No navigation paths are stubbed here: the manifest (`module.yaml`
  // `path:` entries, asserted in `definition.test.ts`) is what ships the
  // chart and trial-balance links in production. The shell only needs
  // the enabled modules to mount the frontend routes below.
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [],
      enabled_modules: ["accounting"],
    }),
  );
  await stubFeatureVerdicts(page, [
    { id: "accounting.posting", available: true, provider: "accounting" },
    { id: "accounting.trial_balance", available: true, provider: "accounting" },
    { id: "accounting.statements", available: true, provider: "accounting" },
  ]);
  // Predicate, not a glob: the list carries `?limit=`/`order_by` params.
  await page.route(
    (url) => url.pathname === "/api/v1/resource/accounting.Account",
    async (route) => json(route, 200, { items: ACCOUNTS, next_cursor: null }),
  );
  // Statement endpoints (issue #62): trial balance, P&L, balance sheet,
  // drill-down and the plain CSV download. Exact paths, so the export
  // routes below never shadow the JSON routes.
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/statements/trial_balance",
    async (route) => json(route, 200, TRIAL_BALANCE),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/statements/profit_loss",
    async (route) => json(route, 200, PROFIT_LOSS),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/statements/balance_sheet",
    async (route) => json(route, 200, BALANCE_SHEET),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/statements/drilldown",
    async (route) => json(route, 200, DRILL_DOWN),
  );
  await page.route(
    (url) =>
      url.pathname === "/api/v1/accounting/statements/trial_balance/export" ||
      url.pathname === "/api/v1/accounting/statements/profit_loss/export" ||
      url.pathname === "/api/v1/accounting/statements/balance_sheet/export",
    async (route) =>
      route.fulfill({
        status: 200,
        contentType: "text/csv",
        headers: { "content-disposition": 'attachment; filename="statement.csv"' },
        body: "Code,Account,Root type\n1000,Assets,Asset\n",
      }),
  );
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test("chart of accounts tree renders groups above their leaves", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/chart");
  await expect(page.getByRole("heading", { name: "Account" })).toBeVisible();
  await expect(page.getByText("Assets")).toBeVisible();
  await expect(page.getByText("Cash in Hand")).toBeVisible();
  await expect(page.getByText("1000")).toBeVisible();
  await expect(page.getByText("1100")).toBeVisible();
});

test("trial balance renders rows with agreeing totals", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/trial-balance");
  await expect(page.getByRole("heading", { name: "Trial balance" })).toBeVisible();
  await expect(page.getByText("Cash in Hand")).toBeVisible();
  await expect(page.getByRole("gridcell", { name: "$100.00" }).first()).toBeVisible();
  await expect(page.getByText("Debit and credit totals agree.")).toBeVisible();
});

test("trial balance expands, collapses and drills into the ledger", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/trial-balance");
  const cash = page.getByRole("button", { name: "Open entries for Cash in Hand" });
  await expect(cash).toBeVisible();
  await page.getByRole("button", { name: "Collapse Assets" }).click();
  await expect(cash).toBeHidden();
  await page.getByRole("button", { name: "Expand Assets" }).click();
  await expect(cash).toBeVisible();
  await cash.click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("link", { name: "JV-2026-00001" })).toHaveAttribute(
    "href",
    "/app/accounting.JournalEntry/entry-1",
  );
});

test("trial balance exports CSV through the download endpoint", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/trial-balance");
  const request = page.waitForRequest((req) =>
    req.url().includes("/api/v1/accounting/statements/trial_balance/export"),
  );
  await page.getByRole("button", { name: "Export CSV" }).click();
  const sent = await request;
  expect(sent.url()).toContain("from_date=");
  expect(sent.url()).toContain("to_date=");
});

test("profit and loss renders income, expense and the net result", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/profit-loss");
  await expect(page.getByRole("heading", { name: "Profit and loss" })).toBeVisible();
  await expect(page.getByRole("treegrid", { name: "Income" })).toBeVisible();
  await expect(page.getByText("Sales")).toBeVisible();
  await expect(page.getByText("$50.00").first()).toBeVisible();
});

test("balance sheet shows current year earnings and the balance check", async ({ page }) => {
  await installBackend(page);
  await signIn(page);
  await page.goto("/app/accounting/balance-sheet");
  await expect(page.getByRole("heading", { name: "Balance sheet" })).toBeVisible();
  await expect(page.getByText("Current year earnings")).toBeVisible();
  await expect(page.getByText("Balanced")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open entries for Cash in Hand" })).toBeVisible();
});
