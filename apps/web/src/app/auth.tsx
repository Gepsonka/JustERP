import { useSessionStore, useI18n } from "@justerp/engine";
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
import { getApi } from "./api.js";
import { getAuthClient, tokenHasTenant, type AuthUser } from "./authClient.js";
import { announceSession, onSessionEvent } from "./sessionChannel.js";
import { clearUserTraces, hasUserTraces } from "./signOutCleanup.js";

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
 * Counts ended sessions: an answer that was still under way when its session
 * ended must not bring that session back.
 */
let endedSessions = 0;

/** Forget the session in this tab. The cleanup follows from the store change. */
function endSession(): void {
  cancelRefresh();
  // Without a session there is nothing to end, and a sign-in under way must
  // not take this for the end of its own.
  if (useSessionStore.getState().userId === null) return;
  endedSessions += 1;
  useSessionStore.getState().clearSession();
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
    endSession();
    return;
  }
  // Somebody else signed in with the shared cookie: the previous user's
  // screens go first, so none of their state carries over.
  const previous = useSessionStore.getState().userId;
  if (previous !== null && previous !== user.id) endSession();
  const session = endedSessions;
  const { token, expiresAt } = await getAuthClient().accessToken();
  if (session !== endedSessions) return;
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
  if (session !== endedSessions) return;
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

  // However a session ends (signed out here or in another tab, expired,
  // replaced by another user), its records leave this tab with it.
  useEffect(
    () =>
      useSessionStore.subscribe((state, before) => {
        if (before.userId !== null && state.userId !== before.userId) {
          void clearUserTraces(queryClient);
        }
      }),
    [queryClient],
  );

  useEffect(
    () =>
      onSessionEvent((event) => {
        const { userId } = useSessionStore.getState();
        if (userId === null) return;
        if (event.type === "signed-out") endSession();
        else if (event.userId !== userId) void refreshAccessToken().catch(endSession);
      }),
    [],
  );

  useEffect(() => {
    let cancelled = false;
    getAuthClient()
      .getUser()
      .then((user) => {
        // A late answer to a page that is gone (or mounted again, in
        // development) says nothing about who has signed in since.
        if (cancelled) return;
        // The session ended while the app was closed.
        if (user === null && hasUserTraces()) void clearUserTraces(queryClient);
        return syncSession(user);
      })
      .catch(() => {
        if (!cancelled) endSession();
      })
      .finally(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, [queryClient]);

  const signIn = useCallback(async (mail: string, password: string): Promise<void> => {
    const user = await getAuthClient().signIn(mail, password);
    announceSession({ type: "signed-in", userId: user.id });
    await syncSession(user);
    setLoaded(true);
    if (!useSessionStore.getState().tenantId) throw new NoTenantError();
  }, []);

  const signOut = useCallback(async (): Promise<void> => {
    cancelRefresh();
    await getAuthClient()
      .signOut()
      .catch(() => undefined);
    endSession();
    announceSession({ type: "signed-out" });
  }, []);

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
