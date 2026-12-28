import { describe, expect, it } from "vitest";
import { buildZodSchema, isEditable, withReadOnlyFields } from "../src/schema.js";
import type { EntityMeta } from "../src/types.js";

function metaWith(fields: EntityMeta["fields"]): EntityMeta {
  return {
    key: "crm.Customer",
    module: "crm",
    table: "crm.customer",
    label: "Customer",
    metadata_version: 1,
    fields,
    views: {},
  };
}

describe("buildZodSchema", () => {
  it("marks required fields and blocks empty", () => {
    const schema = buildZodSchema(
      metaWith([{ name: "customer_name", type: "text", required: true }]),
    );
    expect(schema.safeParse({}).success).toBe(false);
    expect(schema.safeParse({ customer_name: "" }).success).toBe(false);
    expect(schema.safeParse({ customer_name: " \t\n" }).success).toBe(false);
    expect(schema.safeParse({ customer_name: " Acme" }).data).toEqual({ customer_name: " Acme" });
  });

  it("leaves a blank required cell with a default to the server", () => {
    const fields = [
      { name: "kind", type: "data", required: true, default: "Sale" },
      { name: "item", type: "data", required: true },
    ];
    const schema = buildZodSchema(
      metaWith([{ name: "lines", type: "table", options: { fields } }]),
    );
    expect(schema.safeParse({ lines: [{ item: "x" }] }).success).toBe(true);
    expect(schema.safeParse({ lines: [{ kind: "Sale", item: " " }] }).success).toBe(false);
  });

  it("refuses an emptied required cell that has a default, as the server does", () => {
    const fields = [
      { name: "batch", label: "Batch", type: "data", required: true, default: "B-1" },
      { name: "count", type: "int", required: true, default: 3 },
      { name: "rate", type: "currency", required: true, default: "1.5" },
      // The server knows what belongs here: a new row leaves it empty.
      { name: "account", type: "data", required: true, default: "x", server_default: true },
    ];
    const schema = buildZodSchema(
      metaWith([{ name: "lines", type: "table", options: { fields } }]),
    );
    expect(schema.safeParse({ lines: [{ account: null }] }).success).toBe(true);
    for (const row of [{ batch: null }, { batch: " " }, { count: null }, { rate: "" }]) {
      expect(schema.safeParse({ lines: [row] }).success, JSON.stringify(row)).toBe(false);
    }
    const emptied = schema.safeParse({ lines: [{ batch: null }] });
    expect(emptied.error?.issues).toMatchObject([
      { path: ["lines", 0, "batch"], message: "Batch is required" },
    ]);
  });

  it("accepts the deprecated entity alias", () => {
    const schema = buildZodSchema({
      key: "crm.Customer",
      entity: "crm.Customer",
      module: "crm",
      table: "crm.customer",
      label: "Customer",
      metadata_version: 1,
      fields: [{ name: "customer_name", type: "text", required: true }],
      views: {},
    });
    expect(schema.safeParse({ customer_name: "Acme" }).success).toBe(true);
  });

  it("covers numeric, boolean, date, select and link types", () => {
    const schema = buildZodSchema(
      metaWith([
        { name: "age", type: "int", required: true },
        { name: "total", type: "decimal" },
        { name: "active", type: "check", required: true },
        { name: "due", type: "date" },
        { name: "status", type: "select", required: true },
        { name: "tags", type: "multi_select" },
        { name: "owner", type: "link" },
      ]),
    );
    const good = schema.safeParse({
      age: 3,
      active: true,
      status: "Open",
      total: "1.5",
      due: "2026-01-01",
      tags: ["a"],
      owner: "00000000-0000-0000-0000-000000000000",
    });
    expect(good.success).toBe(true);
    // Exact strings survive unchanged (the API wire form for `numeric`).
    if (good.success) expect(good.data.total).toBe("1.5");
    // Numbers still parse for older fixtures, normalizing to strings.
    const coerced = schema.safeParse({
      age: 3,
      active: true,
      status: "Open",
      total: 1.5,
    });
    expect(coerced.success).toBe(true);
    if (coerced.success) expect(coerced.data.total).toBe("1.5");
    expect(schema.safeParse({ age: 1.5, active: true, status: "Open" }).success).toBe(false);
    expect(schema.safeParse({ age: 1, active: "yes", status: "Open" }).success).toBe(false);
  });

  it("accepts API string decimals and rejects malformed input", () => {
    const schema = buildZodSchema(
      metaWith([
        { name: "subtotal", type: "decimal" },
        { name: "grand_total", type: "currency", required: true },
        { name: "tax_rate", type: "percent" },
        { name: "qty", type: "quantity", required: true },
      ]),
    );
    // The live wire form: `"42.98"` parses and round-trips unchanged.
    const good = schema.safeParse({
      subtotal: "39.98",
      grand_total: "42.98",
      tax_rate: "7.5",
      qty: "2",
    });
    expect(good.success).toBe(true);
    if (good.success) {
      expect(good.data.subtotal).toBe("39.98");
      expect(good.data.grand_total).toBe("42.98");
    }
    // Large values beyond float64 stay exact.
    const big = schema.safeParse({
      grand_total: "12345678901234567890.12",
      qty: "1",
    });
    expect(big.success).toBe(true);
    if (big.success) expect(big.data.grand_total).toBe("12345678901234567890.12");
    // Malformed strings fail; cleared optional decimals read as null.
    expect(schema.safeParse({ grand_total: "abc", qty: "1" }).success).toBe(false);
    expect(schema.safeParse({ grand_total: "42.98", qty: "1", subtotal: null }).success).toBe(true);
    // Missing required decimals fail with the required message.
    const missing = schema.safeParse({ qty: "1" });
    expect(missing.success).toBe(false);
  });

  it("validates decimal columns in child-table rows", () => {
    const schema = buildZodSchema(
      metaWith([
        {
          name: "lines",
          type: "table",
          options: {
            fields: [
              { name: "item", type: "link", required: true },
              { name: "qty", type: "quantity", required: true },
              { name: "rate", type: "decimal" },
              { name: "amount", type: "decimal" },
            ],
          },
        },
      ]),
    );
    const good = schema.safeParse({
      lines: [{ item: "00000000-0000-0000-0000-000000000000", qty: "2", rate: "19.99" }],
    });
    expect(good.success).toBe(true);
    expect(
      schema.safeParse({ lines: [{ item: "00000000-0000-0000-0000-000000000000", qty: "two" }] })
        .success,
    ).toBe(false);
    expect(
      schema.safeParse({
        lines: [{ item: "00000000-0000-0000-0000-000000000000", qty: "2", rate: null }],
      }).success,
    ).toBe(true);
  });

  it("lets optional fields accept null from cleared widgets", () => {
    const schema = buildZodSchema(metaWith([{ name: "phone", type: "data" }]));
    expect(schema.safeParse({}).success).toBe(true);
    expect(schema.safeParse({ phone: null }).success).toBe(true);
    expect(schema.safeParse({ phone: "555" }).success).toBe(true);
  });

  it("passes structural types through without blocking", () => {
    const schema = buildZodSchema(
      metaWith([
        { name: "items", type: "table" },
        { name: "payload", type: "json" },
        { name: "total", type: "computed", read_only: true },
      ]),
    );
    expect(schema.safeParse({}).success).toBe(true);
    expect(schema.safeParse({ items: [{ a: 1 }], payload: { x: true } }).success).toBe(true);
  });

  it("validates child-table rows per column when options.fields is present", () => {
    const schema = buildZodSchema(
      metaWith([
        {
          name: "items",
          type: "table",
          options: {
            fields: [
              { name: "item_code", type: "data", required: true },
              { name: "qty", type: "int" },
            ],
          },
        },
      ]),
    );
    expect(schema.safeParse({}).success).toBe(true);
    expect(schema.safeParse({ items: "nope" }).success).toBe(false);
    // Missing the required column fails …
    expect(schema.safeParse({ items: [{ qty: 2 }] }).success).toBe(false);
    // … while a full row passes, engine keys riding along untouched.
    expect(
      schema.safeParse({
        items: [
          {
            id: "00000000-0000-0000-0000-000000000000",
            parent_id: "00000000-0000-0000-0000-000000000001",
            parent_field: "items",
            idx: 0,
            item_code: "WIDGET",
            qty: 2,
          },
        ],
      }).success,
    ).toBe(true);
    // Wrong column types fail, and cleared optional columns read as null.
    expect(schema.safeParse({ items: [{ item_code: "WIDGET", qty: "two" }] }).success).toBe(false);
    expect(schema.safeParse({ items: [{ item_code: "WIDGET", qty: null }] }).success).toBe(true);
  });
});

describe("withReadOnlyFields", () => {
  const meta: EntityMeta = {
    key: "test.Order",
    module: "test",
    table: "test.order",
    label: "Order",
    metadata_version: 1,
    fields: [
      { name: "rate", type: "decimal" },
      {
        name: "lines",
        type: "table",
        options: {
          fields: [
            { name: "item", type: "data" },
            { name: "rate", type: "decimal" },
          ],
        },
      },
    ],
    views: {},
  };
  const openFields = (changed: EntityMeta): string[] =>
    changed.fields.flatMap((field) => [
      ...(isEditable(field) ? [field.name] : []),
      ...(field.options?.fields ?? [])
        .filter(isEditable)
        .map((column) => `${field.name}.${column.name}`),
    ]);

  it("closes a field, and a column without the field of the same name", () => {
    expect(withReadOnlyFields(meta, [])).toBe(meta);
    expect(openFields(withReadOnlyFields(meta, ["rate"]))).toEqual([
      "lines",
      "lines.item",
      "lines.rate",
    ]);
    expect(openFields(withReadOnlyFields(meta, ["lines.rate"]))).toEqual([
      "rate",
      "lines",
      "lines.item",
    ]);
    expect(openFields(meta)).toHaveLength(4);
  });
});
