import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("core frontend module", () => {
  it("registers an empty definition under the core name", () => {
    expect(definition.name).toBe("core");
    expect(definition.widgets ?? {}).toEqual({});
    expect(definition.slots ?? {}).toEqual({});
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
