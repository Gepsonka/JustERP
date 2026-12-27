import { hasUnsavedChanges, useSessionStore, useI18n } from "@justerp/engine";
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
import { getAuthClient } from "./authClient.js";
import { NoTenant, TenantSuspended } from "./NoWorkplace.js";
import { setSignOutPending } from "./pendingSignOut.js";
import {
  endSession,
  isWithoutTenant,
  NoTenantError,
  refreshAccessToken,
  startSession,
  useSessionProblem,
  watchSession,
  watchSignOut,
} from "./session.js";
import { announceSession } from "./sessionChannel.js";
import { SessionUnavailable } from "./SessionNotice.js";
import { clearTenantRecords, clearUserTraces, hasUserTraces } from "./signOutCleanup.js";

type AuthStatus = "loading" | "signed-in" | "signed-out";

interface AuthContextValue {
  status: AuthStatus;
  email: string | null;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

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
        } else if (before.tenantId && state.tenantId !== before.tenantId) {
          // Before the new company's screens are drawn, wherever it was
          // switched: they would show the old company's records first.
          clearTenantRecords(queryClient);
        }
      }),
    [queryClient],
  );

  // A session that goes on in another tenant without the switcher (another tab
  // switched, or this person was put out of the first) leaves its records behind.
  useEffect(() => {
    let last = useSessionStore.getState().tenantId ?? "";
    return useSessionStore.subscribe(({ tenantId: next }) => {
      if (next === null || next === "" || next === last) return;
      if (last !== "") {
        queryClient.clear();
        clearLinkLabelCache();
      }
      last = next;
    });
  }, [queryClient]);

  useEffect(watchSession, []);
  useEffect(watchSignOut, []);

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
        return refreshAccessToken(user);
      })
      // No connection yet: asked again until there is an answer.
      .catch(async () => {
        if (!cancelled) await refreshAccessToken().catch(() => undefined);
      })
      .finally(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, [queryClient]);

  const signIn = useCallback(async (mail: string, password: string): Promise<void> => {
    await startSession(() => getAuthClient().signIn(mail, password));
    setLoaded(true);
    if (isWithoutTenant()) throw new NoTenantError();
  }, []);

  const signOut = useCallback((): Promise<void> => {
    // Nobody waits for the service: `watchSignOut` asks it until it has confirmed.
    setSignOutPending(true);
    endSession();
    announceSession({ type: "signed-out" });
    return Promise.resolve();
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
  const problem = useSessionProblem();
  const location = useLocation();
  if (status === "loading") {
    return <p role="status">{t("auth.require.loading")}</p>;
  }
  // Unsaved input stays on the page, under a notice, until it is discarded.
  if (problem === "suspended" && !(status === "signed-in" && hasUnsavedChanges())) {
    return <TenantSuspended />;
  }
  if (status === "signed-out") {
    if (problem === "no_tenant") return <NoTenant />;
    if (problem === "unavailable") return <SessionUnavailable />;
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return children;
}
