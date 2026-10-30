import { beforeEach, describe, expect, it } from "vitest";
import { useUiStore } from "../src/store/ui.js";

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
});
