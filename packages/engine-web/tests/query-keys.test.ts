import { describe, expect, it } from "vitest";
import { accessKeys } from "../src/query-keys.js";

describe("accessKeys", () => {
  it("keeps the share-right boolean apart from the share list", () => {
    // Regression: useShareRight (boolean) and useShares (rows) once
    // shared one key, so the boolean landed in the list cache and the
    // Share dialog crashed on `.map`.
    expect(accessKeys.shareRight("crm.Customer", "doc-1")).not.toEqual(
      accessKeys.shares("crm.Customer", "doc-1"),
    );
  });

  it("scopes user permissions per member", () => {
    expect(accessKeys.userPermissions("user-1")).not.toEqual(accessKeys.userPermissions("user-2"));
    expect(accessKeys.userPermissions(null)).toContain("all");
  });
});
