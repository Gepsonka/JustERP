import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("invoicing frontend module", () => {
  it("registers the conversion action on the four source forms", () => {
    expect(definition.name).toBe("invoicing");
    expect(definition.widgets ?? {}).toEqual({
      "invoicing.InvoiceSettings.base_currency": expect.any(Function),
      "invoicing.SalesInvoice.customer_id": expect.any(Function),
      "invoicing.SalesInvoice.tax_number": expect.any(Function),
      "invoicing.PurchaseInvoice.tax_number": expect.any(Function),
    });
    expect(definition.slots ?? {}).toEqual({
      "invoicing.SalesInvoice.form.notices": expect.any(Function),
      "sales.SalesOrder.form.actions": expect.any(Function),
      "sales.DeliveryNote.form.actions": expect.any(Function),
      "purchasing.PurchaseOrder.form.actions": expect.any(Function),
      "purchasing.PurchaseReceipt.form.actions": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
