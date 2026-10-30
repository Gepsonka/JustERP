import { create } from "zustand";

export interface Session {
  tenantId: string;
  userId: string;
  /** Signed-in email, when known. */
  email?: string;
  /** Supabase access token, mirrored for the API client. Never logged. */
  accessToken?: string;
}

interface SessionState {
  tenantId: string | null;
  userId: string | null;
  email: string | null;
  accessToken: string | null;
  setSession: (session: Session) => void;
  clearSession: () => void;
}

/** Active tenant + user. Null until auth resolves; gate data hooks on tenantId. */
export const useSessionStore = create<SessionState>()((set) => ({
  tenantId: null,
  userId: null,
  email: null,
  accessToken: null,
  setSession: (session) =>
    set({
      tenantId: session.tenantId,
      userId: session.userId,
      email: session.email ?? null,
      accessToken: session.accessToken ?? null,
    }),
  clearSession: () => set({ tenantId: null, userId: null, email: null, accessToken: null }),
}));
