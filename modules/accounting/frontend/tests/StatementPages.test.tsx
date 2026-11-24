import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX, ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";

vi.mock("@justerp/engine", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/engine")>();
  return {
    ...mod,
    useI18n: () => ({
      language: "en",
      t: (key: string, args?: Record<string, unknown>) =>
        args === undefined ? key : `${key} ${JSON.stringify(args)}`,
      setLanguage: () => undefined,
      ready: true,
      direction: "ltr",
      languages: [],
    }),
  };
});

const { TrialBalancePage } = await import("../src/TrialBalancePage.js");
const { ProfitLossPage } = await import("../src/ProfitLossPage.js");
const { BalanceSheetPage } = await import("../src/BalanceSheetPage.js");
const { StatementTreeGrid } = await import("../src/StatementTreeGrid.js");
type TrialBalanceStatementRow = import("../src/accountingApi.js").TrialBalanceStatementRow;
type ProfitAndLossRow = import("../src/accountingApi.js").ProfitAndLossRow;
type BalanceSheetRow = import("../src/accountingApi.js").BalanceSheetRow;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function shell(node: ReactNode): JSX.Element {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>
  );
}

interface StubResponse {
  status?: number;
  ok?: boolean;
  body: unknown;
}

function stubFetch(handler: (url: string) => StubResponse): ReturnType<typeof vi.fn> {
  const mock = vi.fn(async (url: string) => {
    const result = handler(url);
    return {
      status: result.status ?? 200,
      ok: result.ok ?? true,
      headers: new Headers(),
      json: async () => result.body,
      blob: async () => new Blob(["Code,Account\n"]),
    };
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function tbRow(overrides: Partial<TrialBalanceStatementRow>): TrialBalanceStatementRow {
  return {
    account: "acc",
    account_code: "1000",
    account_name: "Account",
    root_type: "Asset",
    account_type: "none",
    parent_account: null,
    is_group: false,
    depth: 0,
    opening_debit: ["0.00", "100.00"],
    opening_credit: ["0.00", "0.00"],
    period_debit: ["100.00", "50.00"],
    period_credit: ["0.00", "0.00"],
    closing_debit: ["100.00", "150.00"],
    closing_credit: ["0.00", "0.00"],
    closing_net: ["100.00", "150.00"],
    changes: [null, { absolute: "50.00", percent: "50.00" }],
    ...overrides,
  };
}

function plRow(overrides: Partial<ProfitAndLossRow>): ProfitAndLossRow {
  return {
    account: "acc",
    account_code: "4000",
    account_name: "Account",
    root_type: "Income",
    account_type: "none",
    parent_account: null,
    is_group: false,
    depth: 0,
    amounts: ["0.00", "0.00"],
    changes: [null, null],
    ...overrides,
  };
}

function bsRow(overrides: Partial<BalanceSheetRow>): BalanceSheetRow {
  return {
    account: "acc",
    account_code: "1000",
    account_name: "Account",
    root_type: "Asset",
    account_type: "none",
    parent_account: null,
    is_group: false,
    depth: 0,
    amounts: ["100.00", "120.00"],
    changes: [null, { absolute: "20.00", percent: "20.00" }],
    synthetic: null,
    ...overrides,
  };
}

const COLUMNS = [
  { label: "2026-01-01 - 2026-01-31", start_date: "2026-01-01", end_date: "2026-01-31" },
  { label: "2026-02-01 - 2026-02-28", start_date: "2026-02-01", end_date: "2026-02-28" },
];

const TB = {
  kind: "trial_balance",
  currency: "USD",
  columns: COLUMNS,
  rows: [
    tbRow({
      account: "assets",
      account_code: "1000",
      account_name: "Assets",
      is_group: true,
      depth: 0,
    }),
    tbRow({
      account: "cash",
      account_code: "1100",
      account_name: "Cash",
      parent_account: "assets",
      depth: 1,
      closing_net: ["100.00", "150.00"],
    }),
    tbRow({
      account: "sales",
      account_code: "4000",
      account_name: "Sales",
      root_type: "Income",
      parent_account: null,
      depth: 0,
      opening_debit: ["0.00", "0.00"],
      opening_credit: ["0.00", "100.00"],
      period_debit: ["0.00", "0.00"],
      period_credit: ["100.00", "50.00"],
      closing_debit: ["0.00", "0.00"],
      closing_credit: ["100.00", "150.00"],
      closing_net: ["-100.00", "-150.00"],
      changes: [null, { absolute: "-50.00", percent: "50.00" }],
    }),
  ],
  total_opening_debit: ["0.00", "100.00"],
  total_opening_credit: ["0.00", "100.00"],
  total_period_debit: ["100.00", "50.00"],
  total_period_credit: ["100.00", "50.00"],
  total_closing_debit: ["100.00", "150.00"],
  total_closing_credit: ["100.00", "150.00"],
};

const DRILL = {
  account: "cash",
  account_code: "1100",
  account_name: "Cash",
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
  items: [
    {
      id: "entry-1",
      posting_date: "2026-01-10",
      account: "cash",
      account_code: "1100",
      account_name: "Cash",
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
      voucher: { entity: "accounting.JournalEntry", id: "jv-1", name: "JV-2026-00001" },
    },
  ],
};

describe("TrialBalancePage", () => {
  it("shows opening, movement and closing columns, expands the tree and drills down", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch((url) =>
      url.includes("/drilldown") ? { body: DRILL } : { body: TB },
    );
    render(shell(<TrialBalancePage />));
    expect(
      await screen.findByRole("heading", { name: "accounting.statements.trial_balance_title" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("treegrid", { name: "accounting.statements.trial_balance_title" }),
    ).toBeVisible();
    expect(
      screen.getAllByRole("columnheader", { name: "accounting.statements.opening_debit" }).length,
    ).toBeGreaterThan(0);
    expect(screen.getAllByText("$150.00").length).toBeGreaterThan(0);
    expect(screen.getByText("accounting.statements.trial_balance_balanced")).toBeVisible();
    expect(
      screen.getAllByRole("columnheader", { name: "accounting.statements.change" }).length,
    ).toBeGreaterThan(0);

    const cash = screen.getByRole("button", {
      name: /accounting\.statements\.open_entries .*Cash/,
    });
    // Collapse the Assets group: its child disappears, expand restores it.
    await user.click(
      screen.getByRole("button", { name: /accounting\.statements\.collapse .*Assets/ }),
    );
    await waitFor(() => expect(cash).not.toBeInTheDocument());
    await user.click(
      screen.getByRole("button", { name: /accounting\.statements\.expand .*Assets/ }),
    );
    const restored = await screen.findByRole("button", {
      name: /accounting\.statements\.open_entries .*Cash/,
    });
    await user.click(restored);
    expect(await screen.findByText(/accounting.statements.drilldown_title/)).toBeVisible();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const drillCall = fetchMock.mock.calls
      .map(([url]) => String(url))
      .find((url) => url.includes("/drilldown"));
    expect(drillCall).toContain("account=cash");
    expect(drillCall).toContain("from_date=");
    expect(drillCall).toContain("to_date=");
    expect(await screen.findByRole("link", { name: "JV-2026-00001" })).toHaveAttribute(
      "href",
      "/app/accounting.JournalEntry/jv-1",
    );
  });

  it("shows a load error instead of an empty table", async () => {
    stubFetch(() => ({ ok: false, status: 500, body: {} }));
    render(shell(<TrialBalancePage />));
    expect(await screen.findByRole("alert")).toHaveTextContent("accounting.statements.load_error");
  });

  it("shows the empty state for a period without postings", async () => {
    stubFetch(() => ({
      body: {
        ...TB,
        rows: [],
        total_opening_debit: ["0.00", "0.00"],
        total_opening_credit: ["0.00", "0.00"],
        total_period_debit: ["0.00", "0.00"],
        total_period_credit: ["0.00", "0.00"],
        total_closing_debit: ["0.00", "0.00"],
        total_closing_credit: ["0.00", "0.00"],
      },
    }));
    render(shell(<TrialBalancePage />));
    expect(await screen.findByText("accounting.statements.empty")).toBeVisible();
  });
});

describe("ProfitLossPage", () => {
  const data = {
    kind: "profit_loss",
    currency: "USD",
    columns: COLUMNS,
    rows: [
      plRow({
        account: "income",
        account_code: "4000",
        account_name: "Income",
        is_group: true,
        amounts: ["70.00", "50.00"],
        changes: [null, { absolute: "-20.00", percent: "-28.57" }],
      }),
      plRow({
        account: "sales",
        account_code: "4100",
        account_name: "Sales",
        parent_account: "income",
        depth: 1,
        amounts: ["70.00", "50.00"],
        changes: [null, { absolute: "-20.00", percent: "-28.57" }],
      }),
      plRow({
        account: "expense",
        account_code: "5000",
        account_name: "Expense",
        root_type: "Expense",
        is_group: true,
        amounts: ["20.00", "5.00"],
        changes: [null, { absolute: "-15.00", percent: "-75.00" }],
      }),
      plRow({
        account: "office",
        account_code: "5100",
        account_name: "Office",
        root_type: "Expense",
        parent_account: "expense",
        depth: 1,
        amounts: ["20.00", "5.00"],
        changes: [null, { absolute: "-15.00", percent: "-75.00" }],
      }),
    ],
    income_total: ["70.00", "50.00"],
    expense_total: ["20.00", "5.00"],
    net_profit: ["50.00", "45.00"],
    net_profit_changes: [null, { absolute: "-5.00", percent: "-10.00" }],
  };

  it("separates income and expense, totals the net result and drills into a line", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch((url) =>
      url.includes("/drilldown") ? { body: DRILL } : { body: data },
    );
    render(shell(<ProfitLossPage />));
    expect(
      await screen.findByRole("heading", { name: "accounting.statements.profit_loss_title" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("treegrid", { name: "accounting.statements.income" }),
    ).toBeVisible();
    expect(screen.getByRole("treegrid", { name: "accounting.statements.expense" })).toBeVisible();
    expect(screen.getByText("accounting.statements.net_profit")).toBeVisible();
    expect(screen.getAllByText("$50.00").length).toBeGreaterThan(0);
    await user.click(
      screen.getByRole("button", { name: /accounting\.statements\.open_entries .*Sales/ }),
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const drillCall = fetchMock.mock.calls
      .map(([url]) => String(url))
      .find((url) => url.includes("/drilldown"));
    expect(drillCall).toContain("account=sales");
  });
});

describe("BalanceSheetPage", () => {
  const data = {
    kind: "balance_sheet",
    currency: "USD",
    columns: [
      { label: "As of 2026-01-31", start_date: null, end_date: "2026-01-31" },
      { label: "As of 2026-02-28", start_date: null, end_date: "2026-02-28" },
    ],
    rows: [
      bsRow({ account: "assets", account_code: "1000", account_name: "Assets", is_group: true }),
      bsRow({
        account: "cash",
        account_code: "1100",
        account_name: "Cash",
        parent_account: "assets",
        depth: 1,
      }),
      bsRow({
        account: "equity",
        account_code: "3000",
        account_name: "Equity",
        root_type: "Equity",
        is_group: true,
        amounts: ["100.00", "120.00"],
      }),
      bsRow({
        account: null,
        account_code: null,
        account_name: "Current year earnings",
        root_type: "Equity",
        amounts: ["0.00", "20.00"],
        changes: [null, { absolute: "20.00", percent: null }],
        synthetic: "current_earnings",
      }),
    ],
    total_assets: ["100.00", "120.00"],
    total_liabilities: ["0.00", "0.00"],
    total_equity: ["100.00", "120.00"],
    current_earnings: ["0.00", "20.00"],
    difference: ["0.00", "0.00"],
    balanced: true,
  };

  it("shows the sections, current-year earnings and the balance check", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch((url) =>
      url.includes("/drilldown") ? { body: DRILL } : { body: data },
    );
    render(shell(<BalanceSheetPage />));
    expect(
      await screen.findByRole("heading", { name: "accounting.statements.balance_sheet_title" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("treegrid", { name: "accounting.statements.assets" }),
    ).toBeVisible();
    expect(
      screen.getByRole("treegrid", { name: "accounting.statements.liabilities" }),
    ).toBeVisible();
    expect(screen.getByText("Current year earnings")).toBeVisible();
    expect(screen.getByText("accounting.statements.balanced")).toBeVisible();
    expect(
      screen.getAllByRole("columnheader", { name: "accounting.statements.change_percent" }).length,
    ).toBeGreaterThan(0);
    await user.click(
      screen.getByRole("button", { name: /accounting\.statements\.open_entries .*Cash/ }),
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const drillCall = fetchMock.mock.calls
      .map(([url]) => String(url))
      .find((url) => url.includes("/drilldown"));
    expect(drillCall).toContain("account=cash");
    expect(drillCall).not.toContain("from_date");
    expect(drillCall).toContain("to_date=2026-02-28");
  });

  it("surfaces an out-of-balance sheet with the difference", async () => {
    stubFetch(() => ({
      body: {
        ...data,
        balanced: false,
        difference: ["0.00", "5.00"],
      },
    }));
    render(shell(<BalanceSheetPage />));
    expect(await screen.findByText("accounting.statements.unbalanced")).toBeVisible();
    expect(screen.getByText("$5.00")).toBeVisible();
  });
});

describe("StatementTreeGrid accessibility", () => {
  const rows = [
    {
      key: "assets",
      parent: null,
      depth: 0,
      isGroup: true,
      code: "1000",
      label: "Assets",
      accountId: "assets",
      data: "assets",
    },
    {
      key: "cash",
      parent: "assets",
      depth: 1,
      isGroup: false,
      code: "1100",
      label: "Cash",
      accountId: "cash",
      data: "cash",
    },
    {
      key: "bank",
      parent: "assets",
      depth: 1,
      isGroup: false,
      code: "1110",
      label: "Bank",
      accountId: "bank",
      data: "bank",
    },
  ];
  const columns = [{ key: "amount", label: "Amount", render: () => "$1.00" }];

  it("uses a valid treegrid pattern with roving focus and arrow-key expansion", async () => {
    const user = userEvent.setup();
    const onDrillDown = vi.fn();
    render(
      shell(
        <StatementTreeGrid
          ariaLabel="Statement"
          rows={rows}
          columns={columns}
          emptyLabel="Empty"
          onDrillDown={onDrillDown}
        />,
      ),
    );
    const grid = screen.getByRole("treegrid", { name: "Statement" });
    expect(grid).toBeVisible();
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.queryByRole("option")).toBeNull();
    expect(screen.getAllByRole("columnheader")).toHaveLength(3);
    // A treegrid is a single tab stop; arrow keys move the roving focus.
    expect(grid.querySelectorAll('[tabindex="0"]')).toHaveLength(1);
    expect(grid.querySelectorAll('[tabindex="-1"]').length).toBeGreaterThan(0);
    const group = screen.getByRole("row", { name: /Assets/ });
    expect(group).toHaveAttribute("aria-level", "1");
    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(group).toHaveAttribute("tabindex", "0");

    group.focus();
    expect(group).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(onDrillDown).toHaveBeenCalledWith(expect.objectContaining({ key: "assets" }));
    await user.keyboard("{ArrowDown}");
    const cash = screen.getByRole("row", { name: /Cash/ });
    expect(cash).toHaveFocus();
    expect(cash).toHaveAttribute("tabindex", "0");
    await user.keyboard("{ArrowUp}");
    expect(group).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    await waitFor(() => expect(screen.queryByRole("row", { name: /Cash/ })).toBeNull());
    expect(group).toHaveAttribute("aria-expanded", "false");
    await user.keyboard("{ArrowRight}");
    expect(await screen.findByRole("row", { name: /Cash/ })).toBeVisible();

    const cashRow = screen.getByRole("row", { name: /Cash/ });
    cashRow.focus();
    await user.keyboard("{ArrowLeft}");
    expect(group).toHaveFocus();
  });

  it("renders the empty state when no rows are visible", () => {
    render(
      shell(
        <StatementTreeGrid ariaLabel="Statement" rows={[]} columns={columns} emptyLabel="Empty" />,
      ),
    );
    expect(screen.getByRole("status")).toHaveTextContent("Empty");
    expect(screen.getByRole("treegrid", { name: "Statement" })).toBeVisible();
  });
});
