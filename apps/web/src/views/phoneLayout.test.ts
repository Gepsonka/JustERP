import type { FieldDef, LayoutNode } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { itemMeta, orderFormView, orderMeta } from "../test/orderFixtures.js";
import { documentTotals, headlineTotal } from "./documentTotals.js";
import { columnSpecs } from "./listColumns.js";
import { cardFields } from "./recordCardFields.js";

describe("cardFields", () => {
  it("prefers the workflow state, then a status field, then the first select", () => {
    const specs = columnSpecs(orderMeta, null);
    const state = { field: "workflow_state", label: "State", sortable: false, type: "select" };

    expect(cardFields(orderMeta, [...specs, state]).status?.field).toBe("workflow_state");
    expect(cardFields(orderMeta, specs).status?.field).toBe("status");
    const withoutStatus = specs.filter((spec) => spec.field !== "status");
    expect(cardFields(orderMeta, withoutStatus).status?.field).toBe("kind");
  });

  it("lists at most four fields and never repeats the title", () => {
    const meta = { ...orderMeta, title_field: "reference" };
    const { details } = cardFields(meta, columnSpecs(meta, null));
    expect(details.map((spec) => spec.field)).toEqual([
      "main_item",
      "order_date",
      "kind",
      "grand_total",
    ]);
  });
});

describe("documentTotals", () => {
  it("takes the visible currency fields in form order", () => {
    const totals = documentTotals(orderMeta, orderFormView.layout);
    expect(totals.map((field) => field.name)).toEqual(["tax_total", "grand_total"]);
  });

  it("leaves out what a tenant hid, and documents without child rows", () => {
    const hidden: LayoutNode[] = [
      {
        section: { id: "s", hidden: true },
        children: [{ field: { id: "f", field: "tax_total" } }],
      },
      { field: { id: "g", field: "grand_total" } },
    ];
    expect(documentTotals(orderMeta, hidden).map((field) => field.name)).toEqual(["grand_total"]);
    expect(documentTotals(itemMeta, orderFormView.layout)).toEqual([]);
  });

  it("headlines the grand total, also when another amount follows it", () => {
    const amount = (name: string): FieldDef => ({ name, type: "currency" });
    expect(headlineTotal([amount("grand_total"), amount("outstanding_amount")])?.name).toBe(
      "grand_total",
    );
    expect(headlineTotal([amount("amount"), amount("unallocated")])?.name).toBe("unallocated");
    expect(headlineTotal([])).toBeUndefined();
  });
});
