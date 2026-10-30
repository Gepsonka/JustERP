import { create } from "zustand";

export interface Toast {
  id: string;
  title: string;
  description?: string;
  variant: "info" | "success" | "error";
}

interface UiState {
  sidebarOpen: boolean;
  commandPaletteOpen: boolean;
  toasts: Toast[];
  toggleSidebar: () => void;
  setCommandPaletteOpen: (open: boolean) => void;
  pushToast: (toast: Omit<Toast, "id">) => string;
  dismissToast: (id: string) => void;
  clearToasts: () => void;
}

let toastSequence = 0;

/** Client-only shared UI state (sidebar, palette, toasts). Never server data. */
export const useUiStore = create<UiState>()((set) => ({
  sidebarOpen: true,
  commandPaletteOpen: false,
  toasts: [],
  toggleSidebar: () => set((state) => ({ sidebarOpen: !state.sidebarOpen })),
  setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),
  pushToast: (toast) => {
    toastSequence += 1;
    const id = `toast-${toastSequence}`;
    set((state) => ({ toasts: [...state.toasts, { ...toast, id }] }));
    return id;
  },
  dismissToast: (id) => set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) })),
  clearToasts: () => set({ toasts: [] }),
}));
