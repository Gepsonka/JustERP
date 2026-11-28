import { describe, expect, it } from "vitest";
import { accessKeys, metaKeys, navigationKeys } from "../src/query-keys.js";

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

describe("language-scoped metadata keys", () => {
  it("keeps form metadata and navigation caches apart per language", () => {
    expect(metaKeys.detail("crm.Customer", "en")).not.toEqual(
      metaKeys.detail("crm.Customer", "hu"),
    );
    expect(metaKeys.view("crm.Customer", "form", "en")).not.toEqual(
      metaKeys.view("crm.Customer", "form", "hu"),
    );
    expect(navigationKeys.forLanguage("en")).not.toEqual(navigationKeys.forLanguage("hu"));
    expect(metaKeys.detail("crm.Customer", "hu")).toContain("hu");
    expect(navigationKeys.forLanguage("hu")).toContain("hu");
  });
});
