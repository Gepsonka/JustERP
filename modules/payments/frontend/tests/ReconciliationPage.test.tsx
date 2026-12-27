import { I18nProvider } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReconciliationPage } from "../src/ReconciliationPage.js";
import "../src/index.js";

const ACCOUNT = {
  id: "bank-1",
  name: "BANK-00001",
  bank_name: "Main Bank",
  account_number: "123",
  iban: null,
  account: "acc-bank",
  currency_code: "USD",
  active: true,
};

const PAYMENT = {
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

const LINE = {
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
  payment_name: null as string | null,
  matched_amount: "0",
  version: 1,
  suggestions: [{ payment_entry: PAYMENT, score: 95, remaining_amount: "50.00" }],
};

function reconciliation(status: "Unmatched" | "Matched", paymentEntry: string | null) {
  return {
    bank_account: ACCOUNT,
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
        ...LINE,
        status,
        payment_entry: paymentEntry,
        matched_amount: paymentEntry === null ? "0" : "50.00",
        suggestions: paymentEntry === null ? LINE.suggestions : [],
      },
    ],
    payments: [PAYMENT],
    matched_totals: {},
    unmatched_amount: paymentEntry === null ? "50.00" : "0",
    summary: {
      gl_balance: "50.00",
      statement_closing_balance: "50.00",
      difference: "0.00",
      unmatched_amount: paymentEntry === null ? "50.00" : "0",
      currency_code: "USD",
      places: 2,
      as_of: "2026-02-28",
      gl_available: true,
      unavailable_reason: null,
    },
  };
}

function wrap(element: ReactElement): ReactNode {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <I18nProvider initialLanguage="en">{element}</I18nProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("ReconciliationPage", () => {
  it("loads the two panes and matches optimistically", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    let didMatch = false;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url}`);
        let body: unknown = {};
        if (url.includes("payments.BankAccount")) body = { items: [ACCOUNT] };
        else if (url.includes("/reconciliation")) {
          body = reconciliation(didMatch ? "Matched" : "Unmatched", didMatch ? "pay-1" : null);
        } else if (url.includes("/match")) {
          didMatch = true;
          body = { line: { ...LINE, status: "Matched" } };
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve(body),
        });
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    expect(screen.getByText("Main Bank")).toBeInTheDocument();
    expect(screen.getAllByText("$50.00").length).toBeGreaterThan(0);
    expect(screen.getByText(/PAY-2026-00001/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Match" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/payments/statement-lines/line-1/match"),
    );
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
  });

  it("shows the optimistic match before the server answers, then rolls it back", async () => {
    const user = userEvent.setup();
    let finishMatch: ((value: unknown) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve(reconciliation("Unmatched", null)),
          });
        }
        if (url.includes("/match") && init?.method === "POST") {
          return new Promise((resolve) => {
            const previous = finishMatch;
            finishMatch = (value) => {
              previous?.(value);
              resolve(value);
            };
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Match" }));
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
    finishMatch?.({
      ok: false,
      status: 400,
      json: () => Promise.resolve({ title: "payment is used up" }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("payment is used up");
    expect(screen.getByRole("option", { name: /ACME transfer/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Unmatched")).toBeInTheDocument();
  });

  it("un-matches a line and shows the payment name, not its UUID", async () => {
    const user = userEvent.setup();
    let didUnmatch = false;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          const body = didUnmatch
            ? reconciliation("Unmatched", null)
            : reconciliation("Matched", "pay-1");
          if (body.lines[0] !== undefined) body.lines[0].payment_name = "PAY-2026-00001";
          return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
        }
        if (url.includes("/unmatch") && init?.method === "POST") {
          didUnmatch = true;
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ line: { ...LINE, status: "Unmatched" } }),
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText(/PAY-2026-00001/)).toBeInTheDocument();
    expect(screen.queryByText("pay-1")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Un-match" }));
    await waitFor(() => expect(screen.getByText("Unmatched")).toBeInTheDocument());
  });

  it("rolls back the optimistic un-match when the server refuses it", async () => {
    const user = userEvent.setup();
    let finishUnmatch: ((value: unknown) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          const body = reconciliation("Matched", "pay-1");
          if (body.lines[0] !== undefined) body.lines[0].payment_name = "PAY-2026-00001";
          return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
        }
        if (url.includes("/unmatch") && init?.method === "POST") {
          return new Promise((resolve) => {
            const previous = finishUnmatch;
            finishUnmatch = (value) => {
              previous?.(value);
              resolve(value);
            };
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    await screen.findByText(/PAY-2026-00001/);
    await user.click(screen.getByRole("button", { name: "Un-match" }));
    await waitFor(() => expect(screen.getByText("Unmatched")).toBeInTheDocument());
    finishUnmatch?.({
      ok: false,
      status: 400,
      json: () => Promise.resolve({ title: "line is locked" }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("line is locked");
    expect(screen.getByText("Matched")).toBeInTheDocument();
  });

  it("creates and matches a payment from the selected line", async () => {
    const user = userEvent.setup();
    let didCreate = false;
    const calls: string[] = [];
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url}`);
        // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        if (init?.body !== undefined) bodies.push(JSON.parse(String(init.body)));
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () =>
              Promise.resolve(
                didCreate ? reconciliation("Matched", "pay-1") : reconciliation("Unmatched", null),
              ),
          });
        }
        if (url.includes("/create-payment") && init?.method === "POST") {
          didCreate = true;
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ payment: PAYMENT, line: LINE }),
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Party"), "ACME");
    await user.click(screen.getByRole("button", { name: "Create payment" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/payments/statement-lines/line-1/create-payment"),
    );
    expect(bodies).toContainEqual({ party: "ACME" });
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
    // Submitted at once: nothing waits.
    expect(screen.queryByText(/waits for its approval/)).not.toBeInTheDocument();
  });

  it("says that a payment under an approval workflow waits as a draft", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string) => {
        const body = url.includes("payments.BankAccount")
          ? { items: [ACCOUNT] }
          : url.includes("/create-payment")
            ? { payment: { id: "pay-9", name: "PAY-00009", version: 1, docstatus: 0 }, line: LINE }
            : reconciliation("Unmatched", null);
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    await user.type(await screen.findByLabelText("Party"), "ACME");
    await user.click(screen.getByRole("button", { name: "Create payment" }));
    const notice = await screen.findByRole("link", { name: /PAY-00009.*waits for its approval/ });
    expect(notice).toHaveAttribute("href", "/app/payments.PaymentEntry/pay-9");
    expect(screen.queryByText("Matched")).not.toBeInTheDocument();
  });

  it("supports roving focus with Arrow keys and Enter/Space selection", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          const body = reconciliation("Unmatched", null);
          body.lines.push({
            ...LINE,
            id: "line-2",
            name: "BSL-00002",
            description: "Second transfer",
            reference: "TRX-2",
            status: "Unmatched" as const,
            payment_entry: null,
            payment_name: null as string | null,
            matched_amount: "0",
            version: 1,
            suggestions: [],
          });
          return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    const first = await screen.findByRole("option", { name: /ACME transfer/ });
    const second = screen.getByRole("option", { name: /Second transfer/ });
    first.focus();
    await user.keyboard("{ArrowDown}");
    expect(second).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(second);
    first.focus();
    await user.keyboard(" ");
    expect(first).toHaveAttribute("aria-selected", "true");
    second.focus();
    await user.keyboard("{Enter}");
    expect(second).toHaveAttribute("aria-selected", "true");
  });

  it("submits how the file writes numbers and dates, and the opening balance", async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ items: [ACCOUNT] }),
          });
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve(reconciliation("Unmatched", null)),
          });
        }
        if (url.includes("/statements/import") && init?.method === "POST") {
          // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
          bodies.push(JSON.parse(String(init.body)));
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ statement: {}, created: true, line_count: 1 }),
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      }),
    );
    render(wrap(<ReconciliationPage />));
    await screen.findByText("ACME transfer");
    await user.click(screen.getByRole("button", { name: "Import CSV" }));
    const file = new File(
      ["Date;Description;Amount;Reference\n15.02.2026;One;1.234,56;REF\n"],
      "statement.csv",
      {
        type: "text/csv",
      },
    );
    await user.upload(screen.getByLabelText("CSV file"), file);
    fireEvent.change(screen.getByLabelText("Statement date"), {
      target: { value: "2026-02-28" },
    });
    await user.type(screen.getByLabelText("Opening balance (optional)"), "nothing");
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the opening and closing");
    await user.clear(screen.getByLabelText("Opening balance (optional)"));
    await user.clear(screen.getByLabelText("Closing balance"));
    await user.type(screen.getByLabelText("Closing balance"), "1.234,50");
    // What is usual in English is chosen, and this file is written in another way.
    const numbers = screen.getByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toHaveTextContent("With a decimal point (1234.56)");
    await user.click(numbers);
    await user.click(screen.getByRole("option", { name: "With a decimal comma (1234,56)" }));
    const dates = screen.getByRole("combobox", { name: "Dates are written" });
    expect(dates).toHaveTextContent("Month first (01/31/2026)");
    await user.click(dates);
    await user.click(screen.getByRole("option", { name: "Day first (31.01.2026)" }));
    await user.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      opening_balance: "0",
      closing_balance: "1234.50",
      decimal_sign: ",",
      date_order: "dmy",
      mapping: {
        date: "Date",
        description: "Description",
        amount: "Amount",
        reference: "Reference",
      },
    });
    expect(await screen.findByText(/Imported 1 statement line/)).toBeInTheDocument();
  });
});
