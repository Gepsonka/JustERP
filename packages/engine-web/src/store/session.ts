import { create } from "zustand";

export interface Session {
  tenantId: string;
  userId: string;
  /** Signed-in email, when known. */
  email?: string;
  /** Access token (auth sidecar JWT), mirrored for the API client. Never logged. */
  accessToken?: string;
  /** Role names from `GET /api/v1/me` (e.g. `"Tenant Admin"`). Never logged. */
  roles?: string[];
  /**
   * `platform_admin` claim from `GET /api/v1/me`: the operator bit
   * that gates database-level module install/upgrade/uninstall
   * (`ARCHITECTURE.md` §9.7, issue #84). Never logged.
   */
  platformAdmin?: boolean;
}

interface SessionState {
  tenantId: string | null;
  userId: string | null;
  email: string | null;
  accessToken: string | null;
  roles: string[];
  platformAdmin: boolean;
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
  platformAdmin: false,
  setSession: (session) =>
    set({
      tenantId: session.tenantId,
      userId: session.userId,
      email: session.email ?? null,
      accessToken: session.accessToken ?? null,
      roles: session.roles ?? [],
      platformAdmin: session.platformAdmin ?? false,
    }),
  clearSession: () =>
    set({
      tenantId: null,
      userId: null,
      email: null,
      accessToken: null,
      roles: [],
      platformAdmin: false,
    }),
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

/**
 * Whether the signed-in user is a platform operator (issue #84): the
 * `platform_admin` JWT claim gates database-level module
 * install/upgrade/uninstall. Platform-only UI stays hidden otherwise.
 */
export function useIsPlatformAdmin(): boolean {
  return useSessionStore((state) => state.platformAdmin);
}
