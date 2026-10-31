import { create } from "zustand";

export interface Session {
  tenantId: string;
  userId: string;
  /** Signed-in email, when known. */
  email?: string;
  /** Supabase access token, mirrored for the API client. Never logged. */
  accessToken?: string;
  /** Role names from `GET /api/v1/me` (e.g. `"Tenant Admin"`). Never logged. */
  roles?: string[];
}

interface SessionState {
  tenantId: string | null;
  userId: string | null;
  email: string | null;
  accessToken: string | null;
  roles: string[];
  setSession: (session: Session) => void;
  clearSession: () => void;
}

/** Active tenant + user. Null until auth resolves; gate data hooks on tenantId. */
export const useSessionStore = create<SessionState>()((set) => ({
  tenantId: null,
  userId: null,
  email: null,
  accessToken: null,
  roles: [],
  setSession: (session) =>
    set({
      tenantId: session.tenantId,
      userId: session.userId,
      email: session.email ?? null,
      accessToken: session.accessToken ?? null,
      roles: session.roles ?? [],
    }),
  clearSession: () =>
    set({ tenantId: null, userId: null, email: null, accessToken: null, roles: [] }),
}));

/**
 * Whether the signed-in user may manage the tenant (issue #92): the
 * legacy `Tenant Admin` seed plus the `Administrator` / `System Manager`
 * standards the access endpoints accept. Gates every admin UI.
 */
export function useIsTenantAdmin(): boolean {
  return useSessionStore((state) =>
    state.roles.some(
      (role) => role === "Tenant Admin" || role === "Administrator" || role === "System Manager",
    ),
  );
}
