import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("sales frontend module", () => {
  it("registers the quote-to-delivery actions under the sales name", () => {
    expect(definition.name).toBe("sales");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.slots ?? {}).toEqual({
      "sales.Quotation.form.actions": expect.any(Function),
      "sales.SalesOrder.form.actions": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
