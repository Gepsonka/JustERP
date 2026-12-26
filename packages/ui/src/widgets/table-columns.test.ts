import type { FieldDef } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { cardColumns, visibleDetails } from "./table-columns.js";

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
