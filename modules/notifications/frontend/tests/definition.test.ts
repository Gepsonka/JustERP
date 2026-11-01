import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("notifications frontend module", () => {
  it("registers the bell and mobile tab slots and the inbox page under the notifications name", () => {
    expect(definition.name).toBe("notifications");
    expect(definition.slots ?? {}).toEqual({
      "app.header.actions": expect.any(Function),
      "app.mobile.tabs": expect.any(Function),
    });
    expect(definition.routes?.map((route) => route.path)).toEqual(["/app/notifications"]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
