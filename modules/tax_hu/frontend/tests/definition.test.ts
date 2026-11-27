import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("Hungary tax pack frontend", () => {
  it("adds no pages or widgets: the kernel owns the provider picker", () => {
    expect(definition.name).toBe("tax_hu");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
  });
});
