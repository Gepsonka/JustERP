import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("purchasing frontend module", () => {
  it("registers the receipt action under the purchasing name", () => {
    expect(definition.name).toBe("purchasing");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.slots ?? {}).toEqual({
      "purchasing.PurchaseOrder.form.actions": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
