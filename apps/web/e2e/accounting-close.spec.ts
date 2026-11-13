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

const YEAR_ID = "11111111-1111-1111-1111-111111111111";

const YEAR_META = {
  key: "accounting.FiscalYear",
  module: "accounting",
  table: "accounting.fiscal_year",
  label: "Fiscal Year",
  title_field: "year_name",
  search_fields: ["year_name"],
  metadata_version: 1,
  fields: [
    { name: "year_name", type: "data", label: "Fiscal year", required: true },
    { name: "start_date", type: "date", label: "Start date", required: true },
    { name: "end_date", type: "date", label: "End date", required: true },
    { name: "is_closed", type: "check", label: "Closed", read_only: true },
  ],
  views: {},
};

const YEAR_FORM_VIEW = {
  key: "accounting.FiscalYear.form",
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", columns: 2 },
          children: [
            { field: { id: "f_year_name", field: "year_name" } },
            { field: { id: "f_start_date", field: "start_date" } },
            { field: { id: "f_end_date", field: "end_date" } },
            { field: { id: "f_is_closed", field: "is_closed" } },
          ],
        },
      ],
    },
  ],
};

const YEAR_DOC = {
  id: YEAR_ID,
  name: "FY-00001",
  year_name: "FY26",
  start_date: "2026-01-01",
  end_date: "2026-12-31",
  version: 1,
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface CloseState {
  periods: { id: string; period_name: string; is_closed: boolean }[];
  yearClosed: boolean;
  closes: number;
}

/** Stubbed shell + year form + closing endpoints (issue #59 item 12). */
async function installBackend(page: Page, state: CloseState): Promise<void> {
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
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, { navigation: [], enabled_modules: ["accounting"] }),
  );
  await stubFeatureVerdicts(page, [
    { id: "accounting.posting", available: true, provider: "accounting" },
    { id: "accounting.trial_balance", available: true, provider: "accounting" },
  ]);
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/views/form")) return json(route, 200, YEAR_FORM_VIEW);
    return json(route, 200, YEAR_META);
  });
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith(`/resource/accounting.FiscalYear/${YEAR_ID}`)) {
      return json(route, 200, { ...YEAR_DOC, version: 1 });
    }
    if (url.pathname.endsWith("/resource/accounting.Account/search")) {
      return json(route, 200, {
        items: [{ id: "retained-1", name: "ACC-3200", account_name: "Retained Earnings" }],
      });
    }
    if (url.pathname.endsWith("/resource/accounting.Account/retained-1")) {
      return json(route, 200, {
        id: "retained-1",
        name: "ACC-3200",
        account_code: "3200",
        account_name: "Retained Earnings",
      });
    }
    return json(route, 200, { items: [], next_cursor: null });
  });
  await stubEmptyActivity(page);
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
  await page.route(
    (url) => url.pathname === `/api/v1/accounting/years/${YEAR_ID}/status`,
    async (route) =>
      json(route, 200, {
        id: YEAR_ID,
        year_name: "FY26",
        start_date: "2026-01-01",
        end_date: "2026-12-31",
        is_closed: state.yearClosed,
        closed_by: null,
        closed_at: null,
        periods: state.periods.map((period) => ({
          ...period,
          start_date: "2026-01-01",
          end_date: "2026-01-31",
        })),
      }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/accounting/periods/generate",
    async (route) => {
      state.periods = [{ id: "period-1", period_name: "2026-01", is_closed: false }];
      return json(route, 200, ["period-1"]);
    },
  );
  await page.route(
    (url) => url.pathname.endsWith("/close") || url.pathname.endsWith("/reopen"),
    async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.includes("/periods/")) {
        const id = url.pathname.split("/").at(-2) ?? "";
        const period = state.periods.find((item) => item.id === id);
        if (period === undefined) return json(route, 404, { title: "not found" });
        period.is_closed = url.pathname.endsWith("/close");
        return json(route, 200, { id, is_closed: period.is_closed });
      }
      state.yearClosed = url.pathname.endsWith("/close");
      if (state.yearClosed) state.closes += 1;
      return json(route, 200, {
        fiscal_year: YEAR_ID,
        closing_entry: state.yearClosed ? "closing-1" : null,
        is_closed: state.yearClosed,
      });
    },
  );
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test("generate, close and reopen flow through the close panel", async ({ page }) => {
  const state: CloseState = { periods: [], yearClosed: false, closes: 0 };
  await installBackend(page, state);
  await signIn(page);
  await page.goto(`/app/accounting.FiscalYear/${YEAR_ID}`);

  // Generate fills the empty year, then the period can close.
  await page.getByRole("button", { name: "Generate periods" }).click();
  await expect(page.getByRole("button", { name: "Close period 2026-01" })).toBeVisible();
  await page.getByRole("button", { name: "Close period 2026-01" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Confirm", exact: true }).click();
  // The period action flips to Reopen only after the close request lands;
  // "periods closed" is already on screen before it.
  await expect(page.getByRole("button", { name: "Reopen period 2026-01" })).toBeVisible();

  // Closing the year needs a retained account picked from the combobox.
  await page.getByRole("combobox").click();
  await page.getByPlaceholder("Retained-earnings account id").fill("3200");
  await page.getByRole("option", { name: /Retained Earnings/ }).click();
  await page.getByRole("button", { name: "Close period", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Confirm", exact: true }).click();
  // Exact, or the period's "Reopen period 2026-01" button also matches
  // (and can satisfy the wait before the year-close response lands).
  await expect(page.getByRole("button", { name: "Reopen period", exact: true })).toBeVisible();
  expect(state.closes).toBe(1);
  await page.getByRole("button", { name: "Reopen period", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(page.getByRole("button", { name: "Close period", exact: true })).toBeVisible();
});
