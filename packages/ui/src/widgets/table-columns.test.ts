import type { FieldDef } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import {
  cardColumns,
  copyRow,
  gridColumns,
  isUntouched,
  newRow,
  visibleDetails,
} from "./table-columns.js";

function column(name: string, type: string, required = false): FieldDef {
  return { name, type, required };
}

describe("cardColumns", () => {
  it.each([
    [
      "a required link",
      [column("a", "data", true), column("b", "link"), column("c", "link", true)],
      "c",
    ],
    ["any link before text", [column("a", "data", true), column("b", "link")], "b"],
    ["required text before other text", [column("a", "data"), column("b", "text", true)], "b"],
    ["text before numbers", [column("a", "quantity", true), column("b", "select")], "b"],
    ["the first column otherwise", [column("a", "quantity"), column("b", "date")], "a"],
  ])("names the row by %s", (_rule, columns, title) => {
    expect(cardColumns(columns).title?.name).toBe(title);
  });

  it("puts required columns first, then amounts, then the rest", () => {
    const columns = [
      column("note", "data"),
      column("amount", "currency"),
      column("item", "link", true),
      column("qty", "quantity", true),
    ];
    expect(cardColumns(columns).details.map(({ name }) => name)).toEqual(["qty", "amount", "note"]);
  });
});

describe("visibleDetails", () => {
  it("shows at most four filled-in columns", () => {
    const columns = ["a", "b", "c", "d", "e", "f"].map((name) => column(name, "data"));
    const row = { a: "1", b: "", c: "3", d: "4", e: "5", f: "6" };
    expect(visibleDetails(columns, row).map(({ name }) => name)).toEqual(["a", "c", "d", "e"]);
  });

  it("shows a zero only in a required column", () => {
    const columns = [column("qty", "quantity", true), column("discount", "percent")];
    expect(visibleDetails(columns, { qty: "0", discount: "0" }).map(({ name }) => name)).toEqual([
      "qty",
    ]);
  });
});

describe("gridColumns", () => {
  const columns: FieldDef[] = [
    { name: "item", type: "data", label: "Item" },
    { name: "rate", type: "currency", label: "Rate", options: { in_grid: true, width: 120 } },
    { name: "qty", type: "decimal", label: "Quantity", options: { in_grid: true } },
  ];

  it("follows the form view: its choice, its order, its label and width", () => {
    const view = [
      { column: { id: "c_rate", field: "rate", width: 90, label: "Price" } },
      { column: { id: "c_gone", field: "gone" } },
      { column: { id: "c_qty", field: "qty", hidden: true } },
      { column: { id: "c_item", field: "item" } },
    ];
    expect(
      gridColumns(columns, view).map(({ def, width }) => [def.name, def.label, width]),
    ).toEqual([
      ["rate", "Price", 90],
      ["item", "Item", undefined],
    ]);
  });

  it("falls back to the columns the entity marks, then to all of them", () => {
    expect(gridColumns(columns)).toEqual([{ def: columns[1], width: 120 }, { def: columns[2] }]);
    const unmarked = columns.map(({ options: _, ...column }) => column);
    expect(gridColumns(unmarked).map(({ def }) => def.name)).toEqual(["item", "rate", "qty"]);
  });

  it("ignores a width that is no width", () => {
    const view = [{ column: { id: "c", field: "item", width: -5 } }];
    expect(gridColumns(columns, view)).toEqual([{ def: columns[0] }]);
  });
});

describe("copyRow", () => {
  it("takes what a person entered, not the id, the place or computed values", () => {
    const columns: FieldDef[] = [
      { name: "item", type: "data" },
      { name: "amount", type: "currency", read_only: true },
    ];
    expect(copyRow(columns, { id: "l1", idx: 3, item: "Desk", amount: "20" })).toEqual({
      item: "Desk",
    });
  });
});

describe("a new row", () => {
  const columns: FieldDef[] = [
    { name: "kind", type: "select", default: "Sale" },
    { name: "active", type: "check", default: true },
    { name: "rate", type: "currency", default: 0 },
    { name: "price", type: "currency", default: 9, server_default: true },
    { name: "amount", type: "currency", default: 0, read_only: true },
    { name: "note", type: "text" },
  ];

  it("starts with the defaults of the columns a person fills in", () => {
    expect(newRow(columns)).toEqual({ kind: "Sale", active: true, rate: 0 });
  });

  it.each([
    [undefined, {}, true],
    [{ note: "", active: false }, {}, true],
    [{ kind: "Sale", active: true, rate: "0.00", note: null }, newRow(columns), true],
    [{ ...newRow(columns), active: false }, newRow(columns), false],
    [{ ...newRow(columns), kind: null }, newRow(columns), false],
    [{ ...newRow(columns), note: "x" }, newRow(columns), false],
    [{ tags: ["a"] }, { tags: ["a"] }, true],
  ])("knows whether something was typed into %o", (row, started, untouched) => {
    expect(isUntouched(row, started)).toBe(untouched);
  });
});
