import { useSessionStore, useI18n } from "@justerp/engine";
import { clearLinkLabelCache } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type JSX,
  type ReactNode,
} from "react";
import { Navigate, useLocation } from "react-router-dom";
import { applyFavicon, clearBrandBlobCache } from "../theme/branding.js";
import { getApi } from "./api.js";
import { getAuthClient, tokenHasTenant, type AuthUser } from "./authClient.js";
import { clearUserTraces } from "./signOutCleanup.js";

type AuthStatus = "loading" | "signed-in" | "signed-out";

interface AuthContextValue {
  status: AuthStatus;
  email: string | null;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** Refresh the access token this long before it expires. */
const REFRESH_MARGIN_MS = 60_000;
/** Never schedule refreshes closer together than this. */
const MIN_REFRESH_DELAY_MS = 5_000;

let refreshTimer: ReturnType<typeof setTimeout> | null = null;

function cancelRefresh(): void {
  if (refreshTimer !== null) clearTimeout(refreshTimer);
  refreshTimer = null;
}

function scheduleRefresh(expiresAt: number): void {
  cancelRefresh();
  const delay = Math.max(expiresAt - Date.now() - REFRESH_MARGIN_MS, MIN_REFRESH_DELAY_MS);
  refreshTimer = setTimeout(() => {
    void refreshAccessToken().catch(() => undefined);
  }, delay);
}

/** Thrown when the account signs in but belongs to no tenant yet. */
export class NoTenantError extends Error {
  constructor() {
    super("no tenant");
    this.name = "NoTenantError";
  }
}

/**
 * Mirror the sidecar session into the engine session store for API calls:
 * fetch an access token (JWT with the kernel claims), then `/me`. A user
 * without any membership (a brand-new invitee) keeps the token with an
 * empty tenant: enough for the invitation endpoints, never signed in to
 * the shell.
 */
async function syncSession(user: AuthUser | null): Promise<void> {
  if (user === null) {
    cancelRefresh();
    useSessionStore.getState().clearSession();
    return;
  }
  const { token, expiresAt } = await getAuthClient().accessToken();
  // Seed the access token first: the API client reads it from the store,
  // so `/me` below must see the token before the full session lands.
  // (Without this, every real sign-in 401s and bounces back to `/login`.)
  useSessionStore.getState().setSession({
    tenantId: "",
    userId: user.id,
    email: user.email,
    accessToken: token,
  });
  scheduleRefresh(expiresAt);
  if (!tokenHasTenant(token)) return;
  const me = await getApi().getMe();
  useSessionStore.getState().setSession({
    tenantId: me.tenant_id,
    userId: me.user_id,
    email: user.email,
    accessToken: token,
    roles: Array.isArray(me.roles) ? me.roles : [],
    platformAdmin: me.platform_admin,
  });
}

/**
 * Fetch a fresh access token for the current session and mirror it into
 * the session store. Runs before the token expires, and after a tenant
 * switch: the engine's token claims (`erp_core.kernel.claims`) re-read
 * the stored active tenant for every token (`ARCHITECTURE.md` §15.1), so
 * the store lands on the new tenant without a full sign-in.
 */
export async function refreshAccessToken(): Promise<void> {
  await syncSession(await getAuthClient().getUser());
}

/** After `POST /session/switch-tenant`: a token carrying the new tenant. */
export async function refreshSessionAfterSwitch(): Promise<void> {
  await refreshAccessToken();
}

export interface AuthProviderProps {
  children: ReactNode;
}

/**
 * Loads the sidecar session once, then follows the session store: signed
 * in while it holds an access token for a tenant (so a token refresh after
 * a tenant switch or an accepted invitation updates every consumer).
 */
export function AuthProvider({ children }: AuthProviderProps): JSX.Element {
  const queryClient = useQueryClient();
  const [loaded, setLoaded] = useState(false);
  const accessToken = useSessionStore((state) => state.accessToken);
  const tenantId = useSessionStore((state) => state.tenantId);
  const email = useSessionStore((state) => state.email);

  useEffect(() => {
    let cancelled = false;
    getAuthClient()
      .getUser()
      .then((user) => syncSession(user))
      .catch(() => useSessionStore.getState().clearSession())
      .finally(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const signIn = useCallback(async (mail: string, password: string): Promise<void> => {
    const user = await getAuthClient().signIn(mail, password);
    await syncSession(user);
    setLoaded(true);
    if (!useSessionStore.getState().tenantId) throw new NoTenantError();
  }, []);

  const signOut = useCallback(async (): Promise<void> => {
    cancelRefresh();
    await getAuthClient()
      .signOut()
      .catch(() => undefined);
    useSessionStore.getState().clearSession();
    // Session-scoped caches must not leak into the next sign-in: brand
    // blob URLs are revoked (the next tenant must not keep the previous
    // tenant's logo alive) and the favicon link is dropped.
    clearLinkLabelCache();
    clearBrandBlobCache();
    applyFavicon(null);
    await clearUserTraces(queryClient);
  }, [queryClient]);

  const status: AuthStatus = !loaded
    ? "loading"
    : accessToken !== null && tenantId !== null && tenantId !== ""
      ? "signed-in"
      : "signed-out";
  const value = useMemo<AuthContextValue>(
    () => ({ status, email: status === "signed-in" ? email : null, signIn, signOut }),
    [status, email, signIn, signOut],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** Auth state for the shell and login page. Must be used under AuthProvider. */
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (ctx === null) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

export interface RequireAuthProps {
  children: JSX.Element;
}

/** Route guard: anything outside `/login` needs a session. */
export function RequireAuth({ children }: RequireAuthProps): JSX.Element {
  const { t } = useI18n();
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") {
    return <p role="status">{t("auth.require.loading")}</p>;
  }
  if (status === "signed-out") {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return children;
}
