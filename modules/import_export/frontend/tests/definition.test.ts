import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("import_export frontend module", () => {
  it("contributes the list toolbar buttons under the import_export name", () => {
    expect(definition.name).toBe("import_export");
    expect(definition.slots ?? {}).toEqual({
      "{entity}.list.toolbar": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
