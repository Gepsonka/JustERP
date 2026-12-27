import { create } from "zustand";

export interface Toast {
  id: string;
  title: string;
  description?: string;
  variant: "info" | "success" | "error";
  /** Until somebody closes it, for what must not be missed. */
  stays?: boolean;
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

/** How long a toast stays before it auto-dismisses (ms). */
export const TOAST_TTL_MS = 4000;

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
    if (toast.stays === true) return id;
    // Toasts auto-dismiss so a "Saved" confirmation never lingers; the
    // manual dismiss button stays for anyone who wants it gone sooner.
    setTimeout(() => {
      useUiStore.getState().dismissToast(id);
    }, TOAST_TTL_MS);
    return id;
  },
  dismissToast: (id) => set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) })),
  clearToasts: () => set({ toasts: [] }),
}));
