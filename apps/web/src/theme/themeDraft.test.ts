import { describe, expect, it } from "vitest";
import type { ThemeOverride } from "@justerp/ui";
import { mergeThemeLayers } from "./themeDraft.js";

/**
 * Layer merging in the theme editor (issue 109): the TypeScript mirror
 * of `erp_core.metadata.theme.merge_theme_overrides`. The Python API
 * tests pin the server side; these pin the editor preview to the same
 * semantics, so both agree on what a company will see.
 */
const TENANT: ThemeOverride = {
  id: "acme",
  name: "Acme",
  extends: "justerp",
  colors: {
    primary: { light: "#1d4f91", dark: "#7fb0f0" },
    highlight: { light: "#e9a325", dark: "#e9ae45" },
  },
  radius: { "radius-md": "8px" },
};

describe("mergeThemeLayers", () => {
  it("skips null layers", () => {
    expect(mergeThemeLayers(null, null)).toBeNull();
    expect(mergeThemeLayers(null, { ...TENANT })).toEqual(TENANT);
    expect(mergeThemeLayers({ ...TENANT }, null)).toEqual(TENANT);
  });

  it("merges tokens per token and per mode", () => {
    const merged = mergeThemeLayers(TENANT, {
      colors: { primary: { dark: "#9cc3f5" }, sidebar: "#101010" },
      radius: { "radius-md": "12px" },
    });
    expect(merged?.colors?.["primary"]).toEqual({ light: "#1d4f91", dark: "#9cc3f5" });
    expect(merged?.colors?.["highlight"]).toEqual(TENANT.colors?.["highlight"]);
    expect(merged?.colors?.["sidebar"]).toBe("#101010");
    expect(merged?.radius).toEqual({ "radius-md": "12px" });
  });

  it("falls back to the tenant brand identity", () => {
    const merged = mergeThemeLayers(TENANT, { colors: { sidebar: "#101010" } });
    expect(merged?.id).toBe("acme");
    expect(merged?.name).toBe("Acme");
    const own = mergeThemeLayers(TENANT, { id: "acme-berlin", colors: {} });
    expect(own?.id).toBe("acme-berlin");
  });

  it("never mutates its inputs", () => {
    const tenant: ThemeOverride = { colors: { primary: { light: "#1d4f91", dark: "#7fb0f0" } } };
    const company: ThemeOverride = { colors: { primary: { dark: "#9cc3f5" } } };
    mergeThemeLayers(tenant, company);
    expect(tenant).toEqual({ colors: { primary: { light: "#1d4f91", dark: "#7fb0f0" } } });
    expect(company).toEqual({ colors: { primary: { dark: "#9cc3f5" } } });
  });
});
