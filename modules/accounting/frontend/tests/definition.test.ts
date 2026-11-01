import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("accounting frontend module", () => {
  it("registers the chart and trial-balance pages under the accounting name", () => {
    expect(definition.name).toBe("accounting");
    expect(definition.routes?.map((route) => route.path)).toEqual([
      "/app/accounting/chart",
      "/app/accounting/trial-balance",
    ]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
    expect(definition.widgets ?? {}).toEqual({});
    expect(Object.keys(definition.slots ?? {})).toEqual([
      "accounting.FiscalYear.form.footer",
    ]);
  });
});
