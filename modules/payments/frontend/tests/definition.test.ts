import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("payments frontend module", () => {
  it("registers the invoice payment action and the reconciliation route", () => {
    expect(definition.name).toBe("payments");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.slots ?? {}).toEqual({
      "invoicing.SalesInvoice.form.actions": expect.any(Function),
      "invoicing.PurchaseInvoice.form.actions": expect.any(Function),
      "payments.BankStatement.form.actions": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([
      {
        path: "/app/payments/reconciliation",
        component: expect.any(Function),
        permission: "payments.BankStatementLine:read",
      },
    ]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
