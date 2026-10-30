import { describe, expect, it } from "vitest";
import type { EntityMeta } from "../src/types.js";
import { buildZodSchema } from "../src/schema.js";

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
    expect(schema.safeParse({ customer_name: "Acme" }).success).toBe(true);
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
      total: 1.5,
      due: "2026-01-01",
      tags: ["a"],
      owner: "00000000-0000-0000-0000-000000000000",
    });
    expect(good.success).toBe(true);
    expect(schema.safeParse({ age: 1.5, active: true, status: "Open" }).success).toBe(false);
    expect(schema.safeParse({ age: 1, active: "yes", status: "Open" }).success).toBe(false);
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
});
