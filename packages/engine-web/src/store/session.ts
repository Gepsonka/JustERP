import { create } from "zustand";

export interface Session {
  tenantId: string;
  userId: string;
}

interface SessionState {
  tenantId: string | null;
  userId: string | null;
  setSession: (session: Session) => void;
  clearSession: () => void;
}

/** Active tenant + user. Null until auth resolves; gate data hooks on tenantId. */
export const useSessionStore = create<SessionState>()((set) => ({
  tenantId: null,
  userId: null,
  setSession: (session) => set({ tenantId: session.tenantId, userId: session.userId }),
  clearSession: () => set({ tenantId: null, userId: null }),
}));
