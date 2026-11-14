import { describe, expect, it } from "vitest";
import {
  canDisable,
  canEnable,
  filterModules,
  isPlatformJobActive,
  isPlatformJobSucceeded,
  moduleCategories,
  moduleCategory,
  moduleStateLabel,
  UNCATEGORIZED,
  type ModuleSummary,
  type PlatformJob,
} from "../src/modules.js";

function row(overrides: Partial<ModuleSummary> = {}): ModuleSummary {
  return {
    name: "crm",
    title: "CRM",
    application: true,
    category: "Sales",
    summary: "Track leads and opportunities",
    icon: "Users",
    installed: true,
    enabled: false,
    dependents: [],
    unmet_uses: [],
    ...overrides,
  };
}

describe("moduleCategory", () => {
  it("falls back to Uncategorized for a null category", () => {
    expect(moduleCategory(row({ category: null }))).toBe(UNCATEGORIZED);
  });

  it("keeps the manifest category otherwise", () => {
    expect(moduleCategory(row({ category: "Sales" }))).toBe("Sales");
  });
});

describe("moduleCategories", () => {
  it("returns sorted unique categories including the fallback", () => {
    expect(
      moduleCategories([
        row({ category: "Sales" }),
        row({ category: null }),
        row({ category: "Sales" }),
        row({ category: "Inventory" }),
      ]),
    ).toEqual(["Inventory", "Sales", UNCATEGORIZED]);
  });

  it("returns an empty list for an empty catalog", () => {
    expect(moduleCategories([])).toEqual([]);
  });
});

describe("moduleStateLabel", () => {
  it("labels not-installed, enabled and disabled states", () => {
    expect(moduleStateLabel(row({ installed: false, enabled: false }))).toBe("Not installed");
    expect(moduleStateLabel(row({ installed: true, enabled: true }))).toBe("Enabled");
    expect(moduleStateLabel(row({ installed: true, enabled: false }))).toBe("Disabled");
  });
});

describe("canEnable / canDisable", () => {
  it("offers Enable only for installed-but-disabled modules", () => {
    expect(canEnable(row({ installed: true, enabled: false }))).toBe(true);
    expect(canEnable(row({ installed: true, enabled: true }))).toBe(false);
    expect(canEnable(row({ installed: false, enabled: false }))).toBe(false);
  });

  it("offers Disable only for enabled modules", () => {
    expect(canDisable(row({ installed: true, enabled: true }))).toBe(true);
    expect(canDisable(row({ installed: true, enabled: false }))).toBe(false);
    expect(canDisable(row({ installed: false, enabled: false }))).toBe(false);
  });
});

describe("filterModules", () => {
  const catalog = [
    row({
      name: "crm",
      title: "CRM",
      application: true,
      category: "Sales",
      summary: "Track leads and opportunities",
    }),
    row({
      name: "stock",
      title: "Inventory",
      application: true,
      category: "Inventory",
      summary: "Warehouses and stock moves",
    }),
    row({
      name: "base_bridge",
      title: "Base bridge",
      application: false,
      category: null,
      summary: "Technical plumbing",
    }),
  ];

  it("returns everything without a filter", () => {
    expect(filterModules(catalog)).toHaveLength(3);
  });

  it("matches name, title and summary case-insensitively", () => {
    expect(filterModules(catalog, { query: "crm" }).map((item) => item.name)).toEqual(["crm"]);
    expect(filterModules(catalog, { query: "WAREHOUSE" }).map((item) => item.name)).toEqual([
      "stock",
    ]);
    expect(filterModules(catalog, { query: "leads" }).map((item) => item.name)).toEqual(["crm"]);
  });

  it("treats a blank query as no query", () => {
    expect(filterModules(catalog, { query: "   " })).toHaveLength(3);
  });

  it("filters by exact category", () => {
    expect(filterModules(catalog, { category: "Sales" }).map((item) => item.name)).toEqual(["crm"]);
    expect(filterModules(catalog, { category: UNCATEGORIZED }).map((item) => item.name)).toEqual([
      "base_bridge",
    ]);
  });

  it("keeps only applications when appsOnly is set", () => {
    expect(filterModules(catalog, { appsOnly: true }).map((item) => item.name)).toEqual([
      "crm",
      "stock",
    ]);
  });

  it("combines query, category and appsOnly", () => {
    expect(
      filterModules(catalog, { query: "track", category: "Sales", appsOnly: true }).map(
        (item) => item.name,
      ),
    ).toEqual(["crm"]);
    expect(
      filterModules(catalog, { query: "track", category: "Inventory", appsOnly: true }),
    ).toHaveLength(0);
  });
});

describe("platform job states (issue #84)", () => {
  function job(overrides: Partial<PlatformJob> = {}): PlatformJob {
    return {
      id: "job-1",
      operation: "upgrade",
      module: "crm",
      state: "queued",
      progress: {},
      log: "",
      error: null,
      requested_by: "user-1",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      finished_at: null,
      ...overrides,
    };
  }

  it("treats queued and running as active", () => {
    expect(isPlatformJobActive(job({ state: "queued" }))).toBe(true);
    expect(isPlatformJobActive(job({ state: "running" }))).toBe(true);
    expect(isPlatformJobActive(job({ state: "succeeded" }))).toBe(false);
    expect(isPlatformJobActive(job({ state: "failed" }))).toBe(false);
  });

  it("treats only succeeded as succeeded", () => {
    expect(isPlatformJobSucceeded(job({ state: "succeeded" }))).toBe(true);
    expect(isPlatformJobSucceeded(job({ state: "failed" }))).toBe(false);
    expect(isPlatformJobSucceeded(job({ state: "running" }))).toBe(false);
  });
});
