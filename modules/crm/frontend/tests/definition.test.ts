import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("crm frontend module", () => {
  it("registers the lead conversion UI under the crm name", () => {
    expect(definition.name).toBe("crm");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.slots ?? {}).toEqual({
      "crm.Lead.form.footer": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
