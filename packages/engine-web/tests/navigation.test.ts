import { describe, expect, it } from "vitest";
import { groupNavigation, parseNavigationResponse } from "../src/navigation.js";

describe("parseNavigationResponse", () => {
  it("accepts entries with optional icons and enabled modules", () => {
    const response = parseNavigationResponse({
      navigation: [
        { section: "Sales", label: "Customers", path: "/app/crm.Customer" },
        { section: "Sales", label: "Loyalty", path: "/loyalty", icon: "Gift" },
      ],
      enabled_modules: ["crm", "loyalty"],
    });

    expect(response.navigation).toHaveLength(2);
    expect(response.enabled_modules).toEqual(["crm", "loyalty"]);
  });

  it("accepts a response without enabled modules", () => {
    const response = parseNavigationResponse({
      navigation: [{ section: "Setup", label: "Companies", path: "/app/core.Company" }],
    });

    expect(response.navigation).toHaveLength(1);
    expect(response.enabled_modules).toBeUndefined();
  });

  it("rejects entries with relative paths", () => {
    expect(() =>
      parseNavigationResponse({
        navigation: [{ section: "Sales", label: "Loyalty", path: "loyalty" }],
      }),
    ).toThrow(/Invalid navigation response/);
  });

  it("rejects entries with empty labels or sections", () => {
    expect(() =>
      parseNavigationResponse({ navigation: [{ section: "", label: "X", path: "/x" }] }),
    ).toThrow(/Invalid navigation response/);
    expect(() =>
      parseNavigationResponse({ navigation: [{ section: "S", label: "", path: "/x" }] }),
    ).toThrow(/Invalid navigation response/);
  });

  it("rejects non-object payloads", () => {
    expect(() => parseNavigationResponse(null)).toThrow(/Invalid navigation response/);
    expect(() => parseNavigationResponse([])).toThrow(/Invalid navigation response/);
  });
});

describe("groupNavigation", () => {
  it("groups entries by section in first-seen order", () => {
    const sections = groupNavigation([
      { section: "Sales", label: "Customers", path: "/app/crm.Customer" },
      { section: "Setup", label: "Companies", path: "/app/core.Company" },
      { section: "Sales", label: "Loyalty", path: "/loyalty", icon: "Gift" },
    ]);

    expect(sections.map((section) => section.name)).toEqual(["Sales", "Setup"]);
    expect(sections[0]?.items.map((item) => item.label)).toEqual(["Customers", "Loyalty"]);
    expect(sections[1]?.items.map((item) => item.label)).toEqual(["Companies"]);
  });

  it("returns no sections for an empty navigation", () => {
    expect(groupNavigation([])).toEqual([]);
  });
});
