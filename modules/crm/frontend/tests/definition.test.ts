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
    const actions = definition.actions ?? [];
    expect(actions).toHaveLength(1);
    expect(actions[0]).toMatchObject({
      entity: "crm.Lead",
      label: "Convert to opportunity",
      placement: "form.menu",
      feature: "crm.lead_conversion",
    });
    expect(definition.navigation ?? []).toEqual([]);
  });
});
