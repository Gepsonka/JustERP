import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("Hungary tax pack frontend", () => {
  it("replaces only the kernel provider field and adds no pages", () => {
    expect(definition.name).toBe("tax_hu");
    expect(Object.keys(definition.widgets ?? {})).toEqual(["core.TaxSettings.provider"]);
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
  });
});
