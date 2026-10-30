import { describe, expect, it } from "vitest";
import { buildZodSchema } from "../src/schema.js";

describe("buildZodSchema", () => {
  it("marks required fields and blocks empty", () => {
    const schema = buildZodSchema({
      entity: "crm.Customer",
      label: "Customer",
      fields: [{ name: "customer_name", type: "text", required: true }],
    });
    expect(schema.safeParse({}).success).toBe(false);
    expect(schema.safeParse({ customer_name: "Acme" }).success).toBe(true);
  });
});
