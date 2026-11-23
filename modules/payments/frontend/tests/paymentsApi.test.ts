import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  createPaymentFromLine,
  fetchReconciliation,
  importStatement,
  matchLine,
  registerPayment,
  unmatchLine,
} from "../src/paymentsApi.js";

function mockFetch(body: unknown, status = 200): string[] {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      return Promise.resolve({
        ok: status >= 200 && status < 300,
        status,
        json: () => Promise.resolve(body),
      });
    }),
  );
  return calls;
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("payments API client", () => {
  it("posts a payment against the invoice entity and id", async () => {
    const calls = mockFetch({ payment: { id: "p1" }, invoice: {} });
    const result = await registerPayment("invoicing.SalesInvoice", "inv-1", {
      amount: "10",
      posting_date: "2026-02-15",
      payment_account: "acc-1",
    });
    expect(result.payment.id).toBe("p1");
    expect(calls).toEqual([
      "POST /api/v1/payments/invoices/invoicing.SalesInvoice/inv-1/register-payment",
    ]);
  });

  it("loads reconciliation and handles match/unmatch", async () => {
    const calls = mockFetch({ lines: [], bank_account: {}, summary: {} });
    await fetchReconciliation("bank-1");
    expect(calls[0]).toBe("GET /api/v1/payments/reconciliation?bank_account=bank-1");
    await matchLine("line-1", "pay-1");
    expect(calls[1]).toBe("POST /api/v1/payments/statement-lines/line-1/match");
    await unmatchLine("line-1");
    expect(calls[2]).toBe("POST /api/v1/payments/statement-lines/line-1/unmatch");
    await createPaymentFromLine("line-1", { party: "ACME" });
    expect(calls[3]).toBe("POST /api/v1/payments/statement-lines/line-1/create-payment");
  });

  it("sends the CSV mapping to the import route", async () => {
    const calls = mockFetch({ statement: {}, created: true, line_count: 1 });
    const result = await importStatement({
      bank_account: "bank-1",
      statement_date: "2026-02-28",
      opening_balance: "0",
      closing_balance: "10",
      csv_text: "Date,Description,Amount\n2026-02-15,X,10\n",
      mapping: { date: "Date", description: "Description", amount: "Amount" },
    });
    expect(result.line_count).toBe(1);
    expect(calls).toEqual(["POST /api/v1/payments/statements/import"]);
  });
});
