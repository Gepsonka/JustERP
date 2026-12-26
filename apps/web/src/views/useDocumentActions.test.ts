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
    expect(submitPayload(meta, values)).toEqual({ editable: "yes" });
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

    expect(submitPayload(invoice, { lines: [row] })).toEqual({
      lines: [{ id: "row-1", idx: 0, discount_percent: "10", tax_category: null }],
    });
  });
});
