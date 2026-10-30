import { beforeEach, describe, expect, it, vi } from "vitest";
import { TOAST_TTL_MS, useUiStore } from "../src/store/ui.js";
import { fieldLabel, humanizeFieldName, recordTitle } from "../src/labels.js";
import type { EntityMeta } from "../src/types.js";

beforeEach(() => {
  useUiStore.setState({ sidebarOpen: true, commandPaletteOpen: false, toasts: [] });
});

describe("useUiStore", () => {
  it("toggles the sidebar", () => {
    useUiStore.getState().toggleSidebar();
    expect(useUiStore.getState().sidebarOpen).toBe(false);
  });

  it("pushes and dismisses toasts", () => {
    const id = useUiStore.getState().pushToast({ title: "Saved", variant: "success" });
    expect(useUiStore.getState().toasts).toHaveLength(1);
    useUiStore.getState().dismissToast(id);
    expect(useUiStore.getState().toasts).toHaveLength(0);
  });

  it("auto-dismisses toasts after the TTL", () => {
    vi.useFakeTimers();
    try {
      const id = useUiStore.getState().pushToast({ title: "Saved", variant: "success" });
      expect(useUiStore.getState().toasts.map((toast) => toast.id)).toEqual([id]);
      vi.advanceTimersByTime(TOAST_TTL_MS);
      expect(useUiStore.getState().toasts).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("humanizeFieldName", () => {
  it("humanizes snake_case names", () => {
    expect(humanizeFieldName("customer_name")).toBe("Customer name");
    expect(humanizeFieldName("status")).toBe("Status");
    expect(humanizeFieldName("email")).toBe("Email");
  });
});

describe("fieldLabel", () => {
  it("prefers the compiled label and falls back to a humanized name", () => {
    expect(fieldLabel({ name: "customer_name", label: "Customer name" })).toBe("Customer name");
    expect(fieldLabel({ name: "customer_name" })).toBe("Customer name");
    expect(fieldLabel({ name: "status", label: "  " })).toBe("Status");
  });
});

describe("recordTitle", () => {
  const meta = {
    key: "crm.Customer",
    module: "crm",
    table: "crm.customer",
    label: "Customer",
    title_field: "customer_name",
    metadata_version: 1,
    fields: [],
    views: {},
  } as EntityMeta;

  it("prefers the title field, then the naming-series name", () => {
    expect(recordTitle(meta, { customer_name: "Acme" })).toBe("Acme");
    expect(recordTitle(meta, { customer_name: "", name: "CUST-00001" })).toBe("CUST-00001");
    expect(recordTitle(meta, {})).toBeNull();
  });
});
