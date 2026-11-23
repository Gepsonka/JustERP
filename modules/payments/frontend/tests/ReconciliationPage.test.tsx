import type { ReactElement, ReactNode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { I18nProvider } from "@justerp/engine";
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
    expect(screen.getAllByText("50.00").length).toBeGreaterThan(0);
    expect(screen.getByText(/PAY-2026-00001/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Match" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/payments/statement-lines/line-1/match"),
    );
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
  });
});
