import type { Document, EntityMeta } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { documentValues, submitPayload } from "./useDocumentActions.js";

const meta = {
  key: "test.Doc",
  module: "test",
  table: "test.doc",
  label: "Doc",
  metadata_version: 1,
  fields: [
    { name: "editable", type: "data" },
    { name: "total", type: "currency", read_only: true },
    { name: "breakdown", type: "table", read_only: true },
    { name: "computed", type: "computed" },
  ],
  views: {},
} as unknown as EntityMeta;

const doc = {
  id: "doc-1",
  editable: "yes",
  total: "10.00",
  breakdown: [{ tax_code: "HU-27" }],
  computed: "server",
  version: 1,
} as unknown as Document;

describe("documentValues", () => {
  it("keeps read-only stored values for display but never submits them", () => {
    const values = documentValues(meta, doc);
    expect(values.total).toBe("10.00");
    expect(values.breakdown).toEqual([{ tax_code: "HU-27" }]);
    expect(values.computed).toBeUndefined();
    expect(submitPayload(meta, values, values)).toEqual({ editable: "yes" });
  });

  it("sends table rows without their read-only columns, and empty cells as null", () => {
    const invoice: EntityMeta = {
      ...meta,
      fields: [
        {
          name: "lines",
          label: "Lines",
          type: "table",
          options: {
            fields: [
              { name: "discount_percent", label: "Discount %", type: "percent" },
              { name: "tax_category", label: "Tax category", type: "data" },
              { name: "amount", label: "Amount", type: "currency", read_only: true },
            ],
          },
        },
      ],
    };
    const row = {
      id: "row-1",
      idx: 0,
      discount_percent: "10",
      tax_category: null,
      amount: "108.00",
    };

    expect(submitPayload(invoice, { lines: [row] }, {})).toEqual({
      lines: [{ id: "row-1", idx: 0, discount_percent: "10", tax_category: null }],
    });
  });
});

describe("submitPayload", () => {
  const value: Partial<Record<string, unknown>> = {
    check: true,
    int: 3,
    decimal: "1.5",
    currency: "1.50",
    percent: "10",
    quantity: "2",
    multi_select: ["Open"],
    attachment: [{ id: "file-1", name: "a.pdf" }],
    image: [{ id: "file-2", name: "b.png" }],
    json: { a: 1 },
  };
  const types = [
    ...["data", "text", "long_text", "rich_text", "int", "decimal", "currency", "percent"],
    ...["quantity", "date", "datetime", "time", "select", "multi_select", "link"],
    ...["dynamic_link", "attachment", "image", "json"],
  ];

  function entityWith(type: string): EntityMeta {
    return { ...meta, fields: [{ name: "f", type, label: "F" }] } as unknown as EntityMeta;
  }

  it.each(types)("sends null for a %s field that was emptied, and only then", (type) => {
    const entity = entityWith(type);
    const filled = { f: value[type] ?? "something" };
    for (const empty of type === "json" ? [null, undefined] : [null, undefined, "", []]) {
      expect(submitPayload(entity, { f: empty }, filled)).toEqual({ f: null });
      expect(submitPayload(entity, { f: empty }, { f: null })).toEqual({});
      expect(submitPayload(entity, { f: empty }, {})).toEqual({});
    }
    expect(submitPayload(entity, filled, filled)).toHaveProperty("f");
  });

  it("keeps values that only look empty", () => {
    const entity = {
      ...meta,
      fields: [
        { name: "done", type: "check" },
        { name: "count", type: "int" },
        { name: "lines", type: "table" },
        { name: "raw", type: "json" },
      ],
    } as unknown as EntityMeta;
    const values = { done: false, count: 0, lines: [], raw: [] };
    const before = { done: true, count: 5, lines: [{}], raw: [1] };
    expect(submitPayload(entity, values, before)).toEqual(values);
  });
});
